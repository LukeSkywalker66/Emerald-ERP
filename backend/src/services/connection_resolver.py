"""Resolución canónica de una conexión por identidad PPPoE (fuente: Mikrotik).

Pipeline dirigido (no escanea OLTs):
    ppp_secrets (pppoe + router_ip + last_caller_id)
        → router_nodes (por router_pub/management_ip/identities)
        → olt_uplinks (mapa manual router+vlan→OLT)
        → si router multi-OLT: MAC→FDB solo sobre las OLTs candidatas
        → enriquecimiento/fallback SmartOLT (subscribers) e ISPCube (connections)

Fuente de resolución (`resolution_source`):
    uplink_vlan | mac_fdb | smartolt | unresolved

Persiste el resultado en `pppoe_resolutions` (tabla canónica paralela, materializada
de noche; las consultas de día la leen y solo resuelven on-demand el delta).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from src.models.beholder import Connection, PPPSecret, Subscriber
from src.models.connection_resolution import PppoeResolution
from src.models.node import RouterNode
from src.models.olt import Olt, OltUplink
from src.olt.mac_fdb import find_mac_in_fdb, normalize_mac, read_ont_by_location


def _format_mac(mac12: Optional[str]) -> Optional[str]:
    if not mac12:
        return None
    return ":".join(mac12[i : i + 2] for i in range(0, 12, 2))


def select_ppp_secret(secrets: list[PPPSecret]) -> Optional[PPPSecret]:
    """Elige determinísticamente la fila `ppp_secrets` canónica de un PPPoE.

    Política ÚNICA compartida por diagnóstico, resolución en vivo y caché:
      1) fila con MAC (`last_caller_id`) y sesión activa (`last_logged_out` vacío);
      2) cualquier fila con MAC;
      3) la primera fila (fallback estable).
    """
    if not secrets:
        return None
    with_mac = [s for s in secrets if s.last_caller_id]
    active = [s for s in with_mac if not (s.last_logged_out or "").strip()]
    if active:
        return active[0]
    if with_mac:
        return with_mac[0]
    return secrets[0]


def _find_router_node(db: Session, router_ip: Optional[str]) -> Optional[RouterNode]:
    if not router_ip:
        return None
    for n in db.query(RouterNode).filter(RouterNode.enabled.is_(True)).all():
        if n.router_pub == router_ip:
            return n
        if router_ip in (n.identities or []):
            return n
    for n in db.query(RouterNode).filter(RouterNode.management_ip == router_ip).all():
        return n
    return None


def _candidate_olts(db: Session, rn: RouterNode) -> list[OltUplink]:
    return (
        db.query(OltUplink)
        .filter(OltUplink.node_id == rn.id, OltUplink.source == "manual")
        .all()
    )


def _subscriber_location(sub: Optional[Subscriber]) -> Optional[dict]:
    """Ubicación canónica (frame/slot/port/onu_id) desde `subscribers` (SmartOLT)."""
    if sub is None:
        return None
    board = (sub.board or "").strip()
    frame, slot = None, None
    if "/" in board:
        parts = board.split("/", 1)
        frame = parts[0].strip() or None
        slot = parts[1].strip() or None
    elif board:
        slot = board
    return {
        "frame": frame,
        "slot": slot,
        "port": (sub.port or "").strip() or None,
        "onu_id": (sub.onu or "").strip() or None,
    }


def _resolve_from_subscriber(db: Session, pppoe: str, connection_id: Optional[int]) -> Optional[dict]:
    """Resuelve OLT + serial + ubicación desde SmartOLT (enriquecedor, no base)."""
    sub = (
        db.query(Subscriber)
        .filter(
            (Subscriber.pppoe_username == pppoe)
            | (Subscriber.connection_id == connection_id)
        )
        .filter(Subscriber.sn.isnot(None))
        .first()
    )
    if sub is None:
        return None
    olt = None
    try:
        smartolt_id = int(sub.olt_id) if sub.olt_id else None
    except (TypeError, ValueError):
        smartolt_id = None
    if smartolt_id is not None:
        olt = db.query(Olt).filter(Olt.smartolt_olt_id == smartolt_id).first()
    if olt is None and sub.olt_name:
        olt = db.query(Olt).filter(Olt.name == sub.olt_name).first()
    if olt is None:
        return None
    return {
        "olt_id": olt.id,
        "serial_number": sub.sn,
        "ont_location": _subscriber_location(sub),
    }


def resolve_connection(db: Session, pppoe: str, router_ip: Optional[str] = None) -> dict:
    """Resuelve una conexión por PPPoE y devuelve un dict listo para `PppoeResolution`.

    No persiste: el job nocturno y el path on-demand deciden cuándo guardar.
    """
    secrets = db.query(PPPSecret).filter(PPPSecret.name == pppoe).all()
    if router_ip:
        secrets = [s for s in secrets if s.router_ip == router_ip]
    # Política única de selección (MAC + sesión activa), compartida con diagnóstico/caché.
    secret = select_ppp_secret(secrets)

    ip = secret.router_ip if secret else router_ip
    mac = secret.last_caller_id if secret else None
    rn = _find_router_node(db, ip)

    # Enriquecimiento ISPCube (no exclusivo)
    connection_id: Optional[int] = None
    in_ispcube = False
    conn = db.query(Connection).filter(Connection.pppoe_username == pppoe).first()
    if conn is not None:
        connection_id = conn.connection_id
        in_ispcube = True

    olt_id: Optional[int] = None
    vlan: Optional[int] = None
    ont_location: Optional[dict] = None
    serial_number: Optional[str] = None
    ont_model: Optional[str] = None
    source = "unresolved"
    error: Optional[str] = None

    if rn is None:
        error = "router no identificado"
    else:
        uplinks = _candidate_olts(db, rn)
        olt_ids = {u.olt_id for u in uplinks}
        if len(olt_ids) == 1:
            # Router de OLT única → directo por mapa manual.
            olt_id = next(iter(olt_ids))
            vlans = {u.vlan for u in uplinks if u.vlan is not None}
            vlan = next(iter(vlans)) if len(vlans) == 1 else None
            source = "uplink_vlan"
        elif len(olt_ids) > 1:
            # Router multi-OLT: desambiguar por MAC→FDB dirigida (solo si hay MAC).
            if mac:
                for u in uplinks:
                    olt = db.get(Olt, u.olt_id)
                    if olt is None:
                        continue
                    fdb = find_mac_in_fdb(olt, mac, vlan=u.vlan)
                    if fdb:
                        olt_id = u.olt_id
                        vlan = fdb.get("vlan")
                        ont_location = fdb.get("location")
                        source = "mac_fdb"
                        # Serial directo desde la OLT (on-demand; 1 SSH extra).
                        info = read_ont_by_location(olt, fdb.get("location"))
                        if info:
                            serial_number = info.get("serial_number")
                            ont_model = info.get("ont_model")
                        break
            if olt_id is None:
                error = "MAC no encontrada en las OLTs candidatas del router"
        else:
            error = "sin uplink manual para el router"

    # Fallback/enriquecimiento SmartOLT (conexiones ISPCube), si la red no resolvió.
    if olt_id is None and connection_id is not None:
        smartolt = _resolve_from_subscriber(db, pppoe, connection_id)
        if smartolt:
            olt_id = smartolt["olt_id"]
            serial_number = smartolt["serial_number"]
            ont_location = smartolt["ont_location"]
            source = "smartolt"
            error = None

    # TR-069 (Fase 2): presencia en GenieACS, on-demand (1 request HTTP).
    tr069_enabled: Optional[bool] = None
    if serial_number:
        try:
            from src.clients import genieacs

            tr069_enabled = genieacs.get_device_by_serial(serial_number) is not None
        except Exception:
            tr069_enabled = None

    return {
        "pppoe_username": pppoe,
        "router_ip": ip,
        "router_node_id": rn.id if rn else None,
        "mac_address": _format_mac(normalize_mac(mac)),
        "olt_id": olt_id,
        "vlan": vlan,
        "serial_number": serial_number,
        "ont_model": ont_model,
        "ont_location": ont_location,
        "connection_id": connection_id,
        "in_ispcube": in_ispcube,
        "tr069_enabled": tr069_enabled,
        "resolution_source": source,
        "resolution_error": error,
    }


def upsert_resolution(db: Session, data: dict) -> PppoeResolution:
    """Inserta o actualiza la fila de `pppoe_resolutions` (no hace commit)."""
    row = (
        db.query(PppoeResolution)
        .filter(
            PppoeResolution.pppoe_username == data["pppoe_username"],
            PppoeResolution.router_ip == data["router_ip"],
        )
        .first()
    )
    now = datetime.now(timezone.utc)
    if row is None:
        row = PppoeResolution(
            pppoe_username=data["pppoe_username"],
            router_ip=data["router_ip"],
        )
        db.add(row)
    # Campos de cosecha (harvest_ont_serials_task): el resolver NO los pisa si ya
    # están poblados y el dato entrante no trae un valor nuevo. Evita que la
    # re-materialización nocturna borre seriales cosechados desde la OLT.
    for field in ("serial_number", "ont_model", "ont_location"):
        incoming = data.get(field)
        if incoming:
            setattr(row, field, incoming)

    for field in (
        "router_node_id",
        "mac_address",
        "olt_id",
        "vlan",
        "connection_id",
        "in_ispcube",
        "tr069_enabled",
        "resolution_source",
        "resolution_error",
    ):
        setattr(row, field, data.get(field))
    row.resolved_at = now
    row.last_seen_at = now
    db.flush()
    return row
