"""Job Celery: materializa la resolución de conexiones en `pppoe_resolutions`.

Corre en paralelo al nightly sync (post-sync, 3:45 AM). No altera `ppp_secrets`,
`connections`, `subscribers` ni `ont_inventory`: solo escribe `pppoe_resolutions`.

Estrategia de escala (evita abrir SSH por cliente):
- Router de OLT única → resolución directa por mapa manual (`olt_uplinks`), sin CLI.
- Router multi-OLT → vuelca la FDB de cada OLT candidata UNA vez y matchea todos los
  clientes del router contra el mapa en memoria.
- Fallback SmartOLT para conexiones ISPCube sin MAC en FDB (offline).
"""
from __future__ import annotations

import logging
from collections import defaultdict
from typing import Optional

from sqlalchemy.orm import Session

from src.celery_app import celery_app
from src.database import SessionLocal
from src.models.beholder import Connection, PPPSecret, Subscriber
from src.models.connection_resolution import PppoeResolution
from src.models.node import RouterNode
from src.models.olt import Olt
from src.olt.mac_fdb import load_fdb_map, location_key, normalize_mac, read_onts_by_location_batch
from src.services.connection_resolver import (
    _candidate_olts,
    _subscriber_location,
    upsert_resolution,
)

logger = logging.getLogger(__name__)


def _fmt_mac(mac12: Optional[str]) -> Optional[str]:
    if not mac12:
        return None
    return ":".join(mac12[i : i + 2] for i in range(0, 12, 2))


def _row(
    s: PPPSecret,
    rn: Optional[RouterNode],
    olt_id: Optional[int],
    vlan: Optional[int],
    serial: Optional[str],
    location: Optional[dict],
    conn_id: Optional[int],
    source: str,
    error: Optional[str],
    model: Optional[str] = None,
) -> dict:
    return {
        "pppoe_username": s.name,
        "router_ip": s.router_ip,
        "router_node_id": rn.id if rn else None,
        "mac_address": _fmt_mac(normalize_mac(s.last_caller_id)),
        "olt_id": olt_id,
        "vlan": vlan,
        "serial_number": serial,
        "ont_model": model,
        "ont_location": location,
        "connection_id": conn_id,
        "in_ispcube": conn_id is not None,
        "resolution_source": source,
        "resolution_error": error,
    }


def _smartolt_resolve(
    s: PPPSecret,
    subs_by_pppoe: dict,
    subs_by_conn: dict,
    olt_by_smartolt: dict,
    olt_by_name: dict,
    conn_id: Optional[int],
) -> tuple[Optional[int], Optional[str], Optional[dict]]:
    """Devuelve (olt_id, serial, location) desde SmartOLT, o (None, None, None)."""
    sub = subs_by_pppoe.get(s.name)
    if sub is None and conn_id is not None:
        sub = subs_by_conn.get(conn_id)
    if sub is None:
        return None, None, None
    try:
        sid = int(sub.olt_id) if sub.olt_id else None
    except (TypeError, ValueError):
        sid = None
    olt_id = olt_by_smartolt.get(sid) if sid is not None else None
    if olt_id is None and sub.olt_name:
        olt_id = olt_by_name.get(sub.olt_name)
    if olt_id is None:
        return None, None, None
    return olt_id, sub.sn, _subscriber_location(sub)


def resolve_all(db: Session, limit: Optional[int] = None) -> dict:
    """Materializa la resolución de todos los PPPoE (o hasta `limit`)."""
    conn_map = {c.pppoe_username: c.connection_id for c in db.query(Connection).all()}

    subs_by_pppoe: dict = {}
    subs_by_conn: dict = {}
    for sub in db.query(Subscriber).filter(Subscriber.sn.isnot(None)).all():
        if sub.pppoe_username:
            subs_by_pppoe[sub.pppoe_username] = sub
        if sub.connection_id is not None:
            subs_by_conn.setdefault(sub.connection_id, sub)

    olt_by_smartolt: dict = {}
    olt_by_name: dict = {}
    for o in db.query(Olt).all():
        if o.smartolt_olt_id is not None:
            try:
                olt_by_smartolt[int(o.smartolt_olt_id)] = o.id
            except (TypeError, ValueError):
                pass
        olt_by_name[o.name] = o.id

    rnodes = db.query(RouterNode).filter(RouterNode.enabled.is_(True)).all()
    node_by_pub: dict = {}
    for n in rnodes:
        if n.router_pub:
            node_by_pub[n.router_pub] = n
        for ip in n.identities or []:
            node_by_pub.setdefault(ip, n)
    node_by_mgmt = {n.management_ip: n for n in rnodes if n.management_ip}

    q = db.query(PPPSecret)
    if limit:
        q = q.limit(limit)
    secrets = q.all()
    by_router: dict = defaultdict(list)
    for s in secrets:
        by_router[s.router_ip].append(s)

    processed = 0
    stats = {"uplink_vlan": 0, "mac_fdb": 0, "smartolt": 0, "unresolved": 0}

    for router_ip, rows in by_router.items():
        rn = node_by_pub.get(router_ip) or node_by_mgmt.get(router_ip)

        if rn is None:
            for s in rows:
                conn_id = conn_map.get(s.name)
                upsert_resolution(
                    db,
                    _row(s, None, None, None, None, None, conn_id, "unresolved", "router no identificado"),
                )
                processed += 1
                stats["unresolved"] += 1
            continue

        uplinks = _candidate_olts(db, rn)
        olt_ids = {u.olt_id for u in uplinks}

        if len(olt_ids) == 1:
            olt_id = next(iter(olt_ids))
            vlans = {u.vlan for u in uplinks if u.vlan is not None}
            vlan = next(iter(vlans)) if len(vlans) == 1 else None
            for s in rows:
                conn_id = conn_map.get(s.name)
                upsert_resolution(
                    db, _row(s, rn, olt_id, vlan, None, None, conn_id, "uplink_vlan", None)
                )
                processed += 1
                stats["uplink_vlan"] += 1
        elif len(olt_ids) > 1:
            # Volcar FDB de cada OLT candidata una sola vez.
            fdb_maps: dict = {}
            olts_by_id: dict = {}
            for u in uplinks:
                olt = db.get(Olt, u.olt_id)
                if olt is not None:
                    olts_by_id[u.olt_id] = olt
                    fdb_maps[u.olt_id] = load_fdb_map(olt, vlan=u.vlan)

            # 1ª pasada: matchear MAC→FDB y agrupar ubicaciones por OLT.
            matched: dict = {}
            locs_by_olt: dict = defaultdict(list)
            for s in rows:
                mac12 = normalize_mac(s.last_caller_id)
                if not mac12:
                    continue
                for oid, fmap in fdb_maps.items():
                    if mac12 in fmap:
                        matched[s] = (oid, fmap[mac12])
                        locs_by_olt[oid].append(fmap[mac12].get("location"))
                        break

            # Cosecha de serial por OLT: UNA conexión SSH por OLT (no por cliente).
            serial_by_loc: dict = {}
            for oid, locs in locs_by_olt.items():
                olt = olts_by_id.get(oid)
                if olt is None:
                    continue
                for key, info in read_onts_by_location_batch(olt, locs).items():
                    serial_by_loc[(oid, key)] = info

            # 2ª pasada: persistir.
            for s in rows:
                conn_id = conn_map.get(s.name)
                hit = matched.get(s)
                if hit is not None:
                    oid, fdb = hit
                    loc = fdb.get("location")
                    info = serial_by_loc.get((oid, location_key(loc))) if loc else None
                    upsert_resolution(
                        db,
                        _row(
                            s, rn, oid, fdb.get("vlan"),
                            info.get("serial_number") if info else None,
                            loc, conn_id, "mac_fdb", None,
                            info.get("ont_model") if info else None,
                        ),
                    )
                    processed += 1
                    stats["mac_fdb"] += 1
                else:
                    olt_id, serial, loc = _smartolt_resolve(
                        s, subs_by_pppoe, subs_by_conn, olt_by_smartolt, olt_by_name, conn_id
                    )
                    if olt_id is not None:
                        upsert_resolution(
                            db, _row(s, rn, olt_id, None, serial, loc, conn_id, "smartolt", None)
                        )
                        stats["smartolt"] += 1
                    else:
                        upsert_resolution(
                            db,
                            _row(
                                s, rn, None, None, None, None, conn_id, "unresolved",
                                "MAC no en FDB y sin SmartOLT",
                            ),
                        )
                        stats["unresolved"] += 1
                    processed += 1
        else:
            # Sin uplink manual: solo SmartOLT.
            for s in rows:
                conn_id = conn_map.get(s.name)
                olt_id, serial, loc = _smartolt_resolve(
                    s, subs_by_pppoe, subs_by_conn, olt_by_smartolt, olt_by_name, conn_id
                )
                if olt_id is not None:
                    upsert_resolution(db, _row(s, rn, olt_id, None, serial, loc, conn_id, "smartolt", None))
                    stats["smartolt"] += 1
                else:
                    upsert_resolution(
                        db, _row(s, rn, None, None, None, None, conn_id, "unresolved", "sin uplink ni SmartOLT")
                    )
                    stats["unresolved"] += 1
                processed += 1

    # TR-069 (Fase 2): enriquecer en lote desde GenieACS (1 request HTTP).
    try:
        from src.clients import genieacs
        from src.clients.genieacs import _serial_forms

        # Sin projection: el NBI de GenieACS no devuelve `_deviceId._SerialNumber`
        # con projection; descargamos los dispositivos completos una sola vez.
        devices = genieacs.get_devices(limit=100000)
        tr069_forms = {
            str((d.get("_deviceId") or {}).get("_SerialNumber") or "").strip().lower()
            for d in devices
        }
        if tr069_forms:
            for row in (
                db.query(PppoeResolution)
                .filter(PppoeResolution.serial_number.isnot(None), PppoeResolution.serial_number != "")
                .all()
            ):
                row.tr069_enabled = any(
                    f.lower() in tr069_forms for f in _serial_forms(row.serial_number)
                )
    except Exception as exc:  # pragma: no cover
        logger.warning(f"TR-069 bulk enrichment falló: {exc}")

    db.commit()
    return {"processed": processed, **stats}


def _record_execution(status: str, detail: str) -> None:
    try:
        from src.services.scheduled_task_service import ScheduledTaskService

        db = SessionLocal()
        try:
            ScheduledTaskService.record_execution(
                db,
                "src.jobs.connection_resolution.resolve_connections_task",
                status,
                detail,
            )
        finally:
            db.close()
    except Exception as exc:  # pragma: no cover
        logger.warning(f"No se pudo registrar ejecución en scheduled_tasks: {exc}")


@celery_app.task(name="src.jobs.connection_resolution.resolve_connections_task", bind=True)
def resolve_connections_task(self):
    """Materializa `pppoe_resolutions` recorriendo `ppp_secrets` (post-sync)."""
    db = SessionLocal()
    try:
        result = resolve_all(db)
        _record_execution(
            "success",
            f"{result['processed']} resueltos "
            f"(uplink_vlan {result['uplink_vlan']}, mac_fdb {result['mac_fdb']}, "
            f"smartolt {result['smartolt']}, unresolved {result['unresolved']})",
        )
        return result
    except Exception as exc:
        db.rollback()
        logger.error(f"Error en connection_resolution: {exc}")
        _record_execution("failed", str(exc)[:2000])
        raise
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    db = SessionLocal()
    try:
        print(resolve_all(db, limit=200))
    finally:
        db.close()
