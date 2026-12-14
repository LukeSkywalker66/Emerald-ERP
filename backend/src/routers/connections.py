"""Router para el panel por conexión (absorbe Beholder).

Expone una vista agregada por conexión: cliente completo (ISPCube), nodo, plan,
ONT, cuenta de TV, conexiones hermanas del mismo cliente y tickets (abiertos +
historial). Reemplaza/expande el diagnóstico Beholder.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from src import config
from src.clients import mikrotik
from src.database import get_db
from src.models import (
    Cliente,
    ClienteEmail,
    ClienteTelefono,
    Connection,
    Node,
    Plan,
    PPPSecret,
    Subscriber,
    Ticket,
    TicketStatus,
)
from src.models.installation import TvAccount
from src.models.inventory import ConnectionAsset, ConnectionAssetStatus
from src.models.cpe import OntInventory
from src.models.olt import Olt
from src.models.connection_resolution import PppoeResolution
from src.models.olt_integration import OltSnmpProfile
from src.models.node import RouterNode
from src.olt.snmp_read import SnmpReader
from src.olt.tplink_cli import TplinkCliReader, is_tplink
from src.olt.zte_cli import ZteCliReader
from src.olt.mac_lookup import lookup_ont_mac
from src.services.diagnosis import consultar_diagnostico
from src.utils.crypto import decrypt_secret
from datetime import datetime, timedelta, timezone

router = APIRouter(tags=["Connections"])


def _connection_summary(conn: Connection) -> dict:
    return {
        "connection_id": conn.connection_id,
        "pppoe_username": conn.pppoe_username,
        "address": conn.direccion,
        "latitude": float(conn.latitude) if conn.latitude is not None else None,
        "longitude": float(conn.longitude) if conn.longitude is not None else None,
        "address_parts": conn.address_parts,
    }


def _graylog_latest_router(pppoe: str) -> Optional[str]:
    """Último `router_ip` conocido del usuario en Graylog (o None)."""
    from src.routers.oraculo import _query_graylog_raw

    try:
        msgs = _query_graylog_raw(pppoe, 20)
    except Exception:
        return None

    for m in reversed(msgs):
        f = m.get("message") or {}
        if f.get("router_ip"):
            return f["router_ip"]
    return None


def _find_router_node_by_pub(db: Session, pub_ip: str) -> Optional[RouterNode]:
    """Busca un RouterNode habilitado cuyo router_pub (o identidades) coincida."""
    if not pub_ip:
        return None
    for n in db.query(RouterNode).filter(RouterNode.enabled.is_(True)).all():
        if n.router_pub == pub_ip:
            return n
        if pub_ip in (n.identities or []):
            return n
    return None


def _location_from_subscriber(sub) -> Optional[dict]:
    """Ubicación canónica de la ONT (frame/slot/port/onu_id) desde `subscribers` (SmartOLT).

    `board` es rack/shelf+slot (Huawei '0/1' => frame 0, slot 1; ZTE '1/4' => shelf 1, slot 4).
    `port` es el puerto PON y `onu` el id de ONU. Junto con el SN, es el "lenguaje base"
    con el que la OLT direcciona una ONT.
    """
    if not sub:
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


def _location_from_inventory(inv) -> Optional[dict]:
    if not inv:
        return None
    loc = {"frame": inv.frame, "slot": inv.slot, "port": inv.port, "onu_id": inv.onu_id}
    return loc if any(v for v in loc.values()) else None


def _merge_location(inv, loc: Optional[dict]) -> None:
    """Rellena huecos de ubicación del inventario canónico desde una fuente secundaria."""
    if inv is None or not loc:
        return
    for attr in ("frame", "slot", "port", "onu_id"):
        if not getattr(inv, attr) and loc.get(attr):
            setattr(inv, attr, loc[attr])


def _location_label(loc: Optional[dict]) -> Optional[str]:
    if not loc:
        return None
    fsp = "/".join(str(loc[k]) for k in ("frame", "slot", "port") if loc.get(k))
    if loc.get("onu_id"):
        return f"{fsp}:{loc['onu_id']}" if fsp else f"ont {loc['onu_id']}"
    return fsp or None


def _olt_from_subscriber(db: Session, sub) -> Optional[Olt]:
    """Resuelve el registro OLT Emerald desde un `Subscriber` (SmartOLT)."""
    if not sub:
        return None
    try:
        smartolt_id = int(sub.olt_id) if sub.olt_id else None
    except (TypeError, ValueError):
        smartolt_id = None
    if smartolt_id is not None:
        olt = db.query(Olt).filter(Olt.smartolt_olt_id == smartolt_id).first()
        if olt:
            return olt
    if sub.olt_name:
        return db.query(Olt).filter(Olt.name == sub.olt_name).first()
    return None


def _resolve_pppoe_router(db: Session, pppoe: str, router_ip: Optional[str] = None) -> tuple[str, int, Optional[RouterNode]]:
    """Resuelve (router_ip, api_port, node) para un PPPoE SIN conexión ISPCube.

    Si `router_ip` viene explícito (el operador eligió un resultado del buscador),
    se usa directo. Orden: 1) router_ip explícito, 2) `ppp_secrets` (el secret PPP
    apunta al router exacto), 3) Graylog (último router_ip conocido), 4) None (sin router).
    """
    if router_ip:
        rn = _find_router_node_by_pub(db, router_ip)
        port = int(rn.api_port or config.MK_PORT) if rn else int(config.MK_PORT)
        return router_ip, port, rn

    from src.services.connection_resolver import select_ppp_secret

    secrets = db.query(PPPSecret).filter(PPPSecret.name == pppoe).all()
    secret = select_ppp_secret(secrets)
    if secret and secret.router_ip:
        rn = _find_router_node_by_pub(db, secret.router_ip)
        port = int(rn.api_port or config.MK_PORT) if rn else int(config.MK_PORT)
        return secret.router_ip, port, rn

    gray = _graylog_latest_router(pppoe)
    if gray:
        rn = _find_router_node_by_pub(db, gray)
        port = int(rn.api_port or config.MK_PORT) if rn else int(config.MK_PORT)
        return gray, port, rn

    return None, int(config.MK_PORT), None


def _topology_from_resolution(db: Session, data: dict) -> Optional[dict]:
    """Arma el `topology` del panel desde el resultado de `resolve_connection`."""
    olt_id = data.get("olt_id")
    if olt_id is None:
        return None
    olt = db.get(Olt, olt_id)
    if olt is None:
        return None
    node_name = None
    if data.get("router_node_id"):
        rn = db.get(RouterNode, data["router_node_id"])
        node_name = rn.name if rn else None
    return {
        "olt": {"id": olt.id, "name": olt.name, "vendor": olt.vendor, "model": olt.model},
        "olt_id": olt.id,
        "vlan": data.get("vlan"),
        "node_id": data.get("router_node_id"),
        "node_name": node_name,
        "router_ip": data.get("router_ip"),
        "evidence": f"pppoe_resolutions:{data.get('resolution_source')}",
        "serial_number": data.get("serial_number"),
        "ont_model": data.get("ont_model"),
        "ont_location": data.get("ont_location"),
        "resolution_source": data.get("resolution_source"),
    }


def _canonical_router_ip_for_pppoe(db: Session, pppoe: str) -> Optional[str]:
    """Router canónico del PPPoE según la política única (`select_ppp_secret`)."""
    from src.services.connection_resolver import select_ppp_secret

    secrets = db.query(PPPSecret).filter(PPPSecret.name == pppoe).all()
    secret = select_ppp_secret(secrets)
    return secret.router_ip if secret and secret.router_ip else None


def _cached_resolution(db: Session, pppoe: str, router_ip: Optional[str]) -> Optional[PppoeResolution]:
    """Resolución cacheada, determinista y sin adivinar el router.

    - Con `router_ip`: coincidencia exacta (la más reciente).
    - Sin `router_ip`: solo devuelve si todas las filas resueltas coinciden en un
      único OLT (el mismo PPPoE en varios routers apunta a la misma OLT). Si hay
      OLTs distintos, devuelve None para forzar resolución en vivo.
    """
    q = db.query(PppoeResolution).filter(
        PppoeResolution.pppoe_username == pppoe,
        PppoeResolution.olt_id.isnot(None),
    )
    if router_ip:
        return (
            q.filter(PppoeResolution.router_ip == router_ip)
            .order_by(PppoeResolution.resolved_at.desc())
            .first()
        )
    rows = q.all()
    if not rows:
        return None
    olt_ids = {r.olt_id for r in rows}
    return rows[0] if len(olt_ids) == 1 else None


UNRESOLVED_TTL = timedelta(minutes=15)


def _recent_unresolved(db: Session, pppoe: str, router_ip: Optional[str]) -> bool:
    """True si hay un intento reciente (dentro de `UNRESOLVED_TTL`) aún sin resolver."""
    q = db.query(PppoeResolution).filter(
        PppoeResolution.pppoe_username == pppoe,
        PppoeResolution.olt_id.is_(None),
    )
    if router_ip:
        q = q.filter(PppoeResolution.router_ip == router_ip)
    row = q.order_by(PppoeResolution.resolved_at.desc()).first()
    if row is None or row.resolved_at is None:
        return False
    return (datetime.now(timezone.utc) - row.resolved_at) < UNRESOLVED_TTL


def _resolve_olt_for_pppoe(
    db: Session, pppoe: str, router_ip: Optional[str] = None, force: bool = False
) -> Optional[dict]:
    """Join PPPoE → router → VLAN → OLT, cache-aware.

    Lee `pppoe_resolutions` (materializada de noche) y, si está fresca, la usa sin
    tocar la red. Si falta o se fuerza (`force=True`), resuelve en vivo
    (uplink_vlan / mac_fdb / smartolt) y persiste el resultado en el caché.

    Si no viene `router_ip`, se deriva el router canónico desde `ppp_secrets`
    (política única) ANTES de mirar la caché, para no devolver el OLT del router
    equivocado cuando el mismo PPPoE existe en varios routers.
    """
    if not router_ip:
        router_ip = _canonical_router_ip_for_pppoe(db, pppoe)

    if not force:
        cached = _cached_resolution(db, pppoe, router_ip)
        if cached is not None and cached.olt_id is not None:
            topo = _topology_from_resolution(
                db,
                {
                    "olt_id": cached.olt_id,
                    "vlan": cached.vlan,
                    "router_node_id": cached.router_node_id,
                    "router_ip": cached.router_ip,
                    "serial_number": cached.serial_number,
                    "ont_model": cached.ont_model,
                    "ont_location": cached.ont_location,
                    "resolution_source": cached.resolution_source,
                },
            )
            if topo:
                return topo
        # 3.8: respetar TTL de intentos recientes sin resolver (evita re-resolver offline).
        if _recent_unresolved(db, pppoe, router_ip):
            return None

    from src.services.connection_resolver import resolve_connection, upsert_resolution

    data = resolve_connection(db, pppoe, router_ip)
    # El serial de TP-Link lo cosecha el job nocturno `harvest_ont_serials_task` (batch);
    # acá no se escanea la OLT (el scan es O(N) por ONT y bloquearía panel/diagnóstico).
    # Solo se persiste si hay identidad de router (PK `pppoe_username + router_ip`).
    if data.get("router_ip"):
        upsert_resolution(db, data)
        db.commit()
    return _topology_from_resolution(db, data)


def _check_node_consistency(
    db: Session,
    pppoe: str,
    node: Optional[Node],
    session: dict,
    declared_ip: str,
) -> dict:
    """Heurística liviana de consistencia de nodo (A + B + C).

    - Si el usuario está activo en el nodo declarado → consistente.
    - Si no está activo, cruza con Graylog (router real) y, si difiere, confirma
      en ese router (si está en el inventario).
    """
    declared_name = node.name if node else None
    declared_active = bool(session.get("active"))
    inconsistency = False
    reason = None
    actual_router = None
    actual_identity = None

    if not declared_active:
        gray_router = _graylog_latest_router(pppoe)
        if gray_router and gray_router != declared_ip:
            inconsistency = True
            actual_router = gray_router
            reason = "No está activo en el nodo declarado; Graylog registra otro router"
            rn = _find_router_node_by_pub(db, gray_router)
            if rn:
                port = int(rn.api_port or config.MK_PORT)
                try:
                    stats = mikrotik.get_session_stats(gray_router, pppoe, port, node=rn)
                except Exception:
                    stats = {}
                if stats.get("active"):
                    actual_identity = stats.get("identity")
                    reason = "La conexión está activa en otro router distinto al nodo declarado"
        else:
            reason = "No se detecta sesión activa en el nodo declarado"

    return {
        "inconsistency": inconsistency,
        "declared_node": declared_name,
        "declared_ip": declared_ip,
        "actual_router": actual_router,
        "actual_identity": actual_identity,
        "reason": reason,
    }


@router.get("/{connection_id}/panel")
def connection_panel(connection_id: int, db: Session = Depends(get_db)):
    """Panel agregado de una conexión: cliente, nodo, plan, ONT, TV, tickets y conexiones hermanas."""
    connection = db.get(Connection, connection_id)
    if not connection:
        raise HTTPException(status_code=404, detail="Conexión no encontrada")

    cliente = db.get(Cliente, connection.customer_id) if connection.customer_id else None
    node = db.get(Node, connection.node_id) if connection.node_id else None
    plan = db.get(Plan, connection.plan_id) if connection.plan_id else None

    phones = (
        [t.number for t in db.query(ClienteTelefono).filter(ClienteTelefono.customer_id == connection.customer_id).all()]
        if connection.customer_id
        else []
    )
    emails = (
        [e.email for e in db.query(ClienteEmail).filter(ClienteEmail.customer_id == connection.customer_id).all()]
        if connection.customer_id
        else []
    )

    # ONT: fuente primaria Subscriber (SmartOLT), fallback ConnectionAsset (inventario).
    sub = (
        db.query(Subscriber)
        .filter(Subscriber.connection_id == connection_id)
        .filter(Subscriber.sn.isnot(None))
        .first()
    )
    if not sub and connection.pppoe_username:
        sub = (
            db.query(Subscriber)
            .filter(Subscriber.pppoe_username == connection.pppoe_username)
            .filter(Subscriber.sn.isnot(None))
            .first()
        )

    asset = (
        db.query(ConnectionAsset)
        .filter(
            ConnectionAsset.connection_id == connection_id,
            ConnectionAsset.status == ConnectionAssetStatus.INSTALLED.value,
        )
        .order_by(ConnectionAsset.installed_at.desc())
        .first()
    )
    asset_model: Optional[str] = None
    if asset and asset.serial_item and asset.serial_item.product:
        asset_model = asset.serial_item.product.name

    serial = sub.sn if sub else (asset.serial_number if asset else None)
    inv = db.query(OntInventory).filter(OntInventory.serial_number == serial).first() if serial else None

    # Ubicación canónica (frame/slot/port/onu_id): fuente canónica OntInventory, fallback Subscriber.
    sub_loc = _location_from_subscriber(sub)
    loc = _location_from_inventory(inv) or sub_loc
    if inv is not None:
        _merge_location(inv, sub_loc)

    ont = {
        "serial_number": serial,
        "model": asset_model,
        "onu_type_id": (sub.onu_type_id if sub else None),
        "olt_name": (sub.olt_name if sub else None),
        "location": loc,
        "location_label": _location_label(loc),
    }

    # Indicador TR-069/OMCI: integrated | provisionable | unsupported | no_profile | unknown.
    omci = {"status": "unknown", "tr069_integrated": False, "omci_provisionable": False, "omci_supported": False}
    if serial:
        try:
            from src.jobs.cpe_inventory import compute_omci_status

            omci = compute_omci_status(db, inv, serial)
        except Exception:
            omci = {"status": "unknown", "tr069_integrated": False, "omci_provisionable": False, "omci_supported": False}

    tv_account = (
        db.query(TvAccount)
        .filter(
            TvAccount.connection_id == connection_id,
            TvAccount.status == "assigned",
        )
        .first()
    )

    # Conexiones hermanas del mismo cliente (navegación).
    siblings = []
    if connection.customer_id:
        sibling_conns = (
            db.query(Connection)
            .filter(Connection.customer_id == connection.customer_id)
            .order_by(Connection.connection_id.asc())
            .all()
        )
        sibling_plan_cache = {
            p.plan_id: p.name
            for p in db.query(Plan).filter(Plan.plan_id.in_([c.plan_id for c in sibling_conns if c.plan_id])).all()
        }
        siblings = [
            {
                **_connection_summary(c),
                "plan_name": sibling_plan_cache.get(c.plan_id),
            }
            for c in sibling_conns
        ]

    open_statuses = [
        TicketStatus.open.value,
        TicketStatus.in_progress.value,
        TicketStatus.pending.value,
        TicketStatus.pending_infra.value,
    ]
    tickets = (
        db.query(Ticket)
        .filter(Ticket.connection_id == connection_id)
        .order_by(Ticket.created_at.desc())
        .limit(50)
        .all()
    )
    open_tickets = [t for t in tickets if t.status.value in open_statuses]
    ticket_history = [t for t in tickets if t.status.value not in open_statuses]

    def _ticket_dict(t: Ticket) -> dict:
        return {
            "id": t.id,
            "subject": t.subject,
            "status": t.status.value if hasattr(t.status, "value") else t.status,
            "priority": t.priority.value if hasattr(t.priority, "value") else t.priority,
            "ticket_type": t.ticket_type.value if hasattr(t.ticket_type, "value") else t.ticket_type,
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }

    return {
        "connection": _connection_summary(connection),
        "client": (
            {
                "id": cliente.id,
                "name": cliente.name,
                "doc_number": cliente.doc_number,
                "address": cliente.address,
                "status": cliente.status,
                "type": cliente.type,
                "code": cliente.code,
                "tax_residence": cliente.tax_residence,
                "raw_data": cliente.raw_data,
                "phones": phones,
                "emails": emails,
            }
            if cliente
            else None
        ),
        "node": (
            {"node_id": node.node_id, "name": node.name, "ip_address": node.ip_address}
            if node
            else None
        ),
        "plan": (
            {"plan_id": plan.plan_id, "name": plan.name, "speed": plan.speed}
            if plan
            else None
        ),
        "ont": ont,
        "omci": omci,
        "tv_account": (
            {"id": tv_account.id, "username": tv_account.username, "status": tv_account.status}
            if tv_account
            else None
        ),
        "sibling_connections": siblings,
        "open_tickets": [_ticket_dict(t) for t in open_tickets],
        "ticket_history": [_ticket_dict(t) for t in ticket_history],
    }


def _ont_panel_for_sub(db: Session, sub) -> tuple[dict, dict]:
    """ont + omci para un `Subscriber` (panel PPPoE sin conexión ISPCube)."""
    serial = sub.sn if sub else None
    inv = db.query(OntInventory).filter(OntInventory.serial_number == serial).first() if serial else None
    sub_loc = _location_from_subscriber(sub)
    loc = _location_from_inventory(inv) or sub_loc
    if inv is not None:
        _merge_location(inv, sub_loc)

    ont = {
        "serial_number": serial,
        "model": None,
        "onu_type_id": (sub.onu_type_id if sub else None),
        "olt_name": (sub.olt_name if sub else None),
        "location": loc,
        "location_label": _location_label(loc),
    }
    omci = {"status": "unknown", "tr069_integrated": False, "omci_provisionable": False, "omci_supported": False}
    if serial:
        try:
            from src.jobs.cpe_inventory import compute_omci_status

            omci = compute_omci_status(db, inv, serial)
        except Exception:
            pass
    return ont, omci


@router.get("/by-pppoe/{pppoe}/panel")
def connection_panel_by_pppoe(
    pppoe: str,
    router_ip: Optional[str] = Query(None, description="IP del router Mikrotik elegido (desambiguación)"),
    db: Session = Depends(get_db),
):
    """Panel para un PPPoE que NO figura en ISPCube (ej. 'agroindustrial1').

    Devuelve la misma forma que `/{connection_id}/panel`, pero `connection`/`client`/
    `node`/`plan` quedan en None cuando no hay fila en `connections`. La ONT se resuelve
    desde `subscribers` (SmartOLT), el diagnóstico/óptica se consultan por PPPoE, y
    `topology` trae el join PPPoE → router → VLAN → OLT desde `olt_uplinks` (mapa manual).
    """
    sub = (
        db.query(Subscriber)
        .filter(Subscriber.pppoe_username == pppoe)
        .filter(Subscriber.sn.isnot(None))
        .first()
    )
    connection = db.query(Connection).filter(Connection.pppoe_username == pppoe).first()

    ont, omci = _ont_panel_for_sub(db, sub)
    topology = _resolve_olt_for_pppoe(db, pppoe, router_ip)

    # 3.5: priorizar la resolución propia (OLT directa) sobre SmartOLT cuando hay datos,
    # y marcar la procedencia para que la UI pueda mostrar de dónde salió cada campo.
    if topology and (topology.get("serial_number") or topology.get("ont_location")):
        if topology.get("serial_number"):
            ont["serial_number"] = topology["serial_number"]
        if topology.get("ont_model"):
            ont["model"] = topology["ont_model"]
        if topology.get("ont_location"):
            ont["location"] = topology["ont_location"]
            ont["location_label"] = _location_label(topology["ont_location"])
        if topology.get("olt"):
            ont["olt_name"] = topology["olt"].get("name") or ont["olt_name"]
        ont["source"] = "resolver"
    elif sub:
        ont["source"] = "smartolt"

    return {
        "connection": (
            _connection_summary(connection) if connection
            else {
                "connection_id": None,
                "pppoe_username": pppoe,
                "address": None,
                "latitude": None,
                "longitude": None,
                "address_parts": None,
            }
        ),
        "client": None,
        "node": None,
        "plan": None,
        "ont": ont,
        "omci": omci,
        "tv_account": None,
        "sibling_connections": [],
        "open_tickets": [],
        "ticket_history": [],
        "source": "pppoe",
        "topology": topology,
    }


@router.post("/by-pppoe/{pppoe}/provision-omci")
def provision_omci_by_pppoe(pppoe: str, db: Session = Depends(get_db)):
    """Provisiona la ONT de un PPPoE SIN conexión ISPCube vía OMCI (on-demand)."""
    from src.jobs.cpe_inventory import provision_ont_omci

    sub = (
        db.query(Subscriber)
        .filter(Subscriber.pppoe_username == pppoe)
        .filter(Subscriber.sn.isnot(None))
        .first()
    )
    serial = sub.sn if sub else None
    if not serial:
        raise HTTPException(status_code=422, detail="Sin serial de ONT para este PPPoE")

    inv = db.query(OntInventory).filter(OntInventory.serial_number == serial).first()
    if inv is None:
        inv = OntInventory(serial_number=serial, source="olt_direct")
        _merge_location(inv, _location_from_subscriber(sub))
        db.add(inv)
        db.commit()
        db.refresh(inv)
    else:
        _merge_location(inv, _location_from_subscriber(sub))

    result = provision_ont_omci(db, inv)
    if not result.get("status"):
        raise HTTPException(
            status_code=422,
            detail=result.get("error") or "No se pudo provisionar la ONT vía OMCI",
        )
    return {
        "ok": True,
        "serial_number": serial,
        "normalization_status": result.get("normalization_status"),
        "tr069_enabled": inv.tr069_enabled,
    }


@router.post("/{connection_id}/provision-omci")
def provision_omci(connection_id: int, db: Session = Depends(get_db)):
    """Provisiona la ONT de la conexión vía OMCI para habilitar TR-069 (on-demand).

    No corre en background: es una acción puntual del operador (operador en el loop).
    """
    from src.jobs.cpe_inventory import provision_ont_omci

    connection = db.get(Connection, connection_id)
    if not connection:
        raise HTTPException(status_code=404, detail="Conexión no encontrada")

    sub = (
        db.query(Subscriber)
        .filter(Subscriber.connection_id == connection_id)
        .filter(Subscriber.sn.isnot(None))
        .first()
    )
    if not sub and connection.pppoe_username:
        sub = (
            db.query(Subscriber)
            .filter(Subscriber.pppoe_username == connection.pppoe_username)
            .filter(Subscriber.sn.isnot(None))
            .first()
        )
    serial = sub.sn if sub else None
    if not serial:
        raise HTTPException(status_code=422, detail="Sin serial de ONT para esta conexión")

    inv = db.query(OntInventory).filter(OntInventory.serial_number == serial).first()
    if inv is None:
        inv = OntInventory(serial_number=serial, connection_id=connection_id, source="olt_direct")
        db.add(inv)
        db.commit()
        db.refresh(inv)

    result = provision_ont_omci(db, inv)
    if not result.get("status"):
        raise HTTPException(
            status_code=422,
            detail=result.get("error") or "No se pudo provisionar la ONT vía OMCI",
        )
    return {
        "ok": True,
        "serial_number": serial,
        "normalization_status": result.get("normalization_status"),
        "tr069_enabled": inv.tr069_enabled,
    }


@router.get("/{connection_id}/diagnosis")
def connection_diagnosis(connection_id: int, db: Session = Depends(get_db)):
    """Diagnóstico en tiempo real: Mikrotik + OLT (SNMP) + base/SmartOLT en paralelo.

    Sigue la lógica del Beholder: cada fuente se consulta por separado y en
    simultáneo (threading), no de forma secuencial.
    """
    connection = db.get(Connection, connection_id)
    if not connection or not connection.pppoe_username:
        raise HTTPException(status_code=404, detail="Conexión sin usuario PPPoE")

    node = db.get(Node, connection.node_id) if connection.node_id else None
    router_ip = node.ip_address if node and node.ip_address else None
    port = int(node.puerto or config.MK_PORT) if node else int(config.MK_PORT)
    pppoe = connection.pppoe_username

    def _mikrotik():
        return mikrotik.get_session_stats(router_ip, pppoe, port)

    def _ont():
        return _read_ont_live(db, connection)

    def _base():
        return consultar_diagnostico(pppoe, router_ip)

    with ThreadPoolExecutor(max_workers=3) as ex:
        f_session = ex.submit(_mikrotik)
        f_ont = ex.submit(_ont)
        f_base = ex.submit(_base)
        session = f_session.result()
        ont_live = f_ont.result()
        base = f_base.result()

    consistency = _check_node_consistency(db, pppoe, node, session, router_ip)

    return {
        "connection_id": connection_id,
        "pppoe_username": pppoe,
        "base": base,
        "session": session,
        "ont_live": ont_live,
        "consistency": consistency,
    }


@router.get("/{connection_id}/session")
def connection_session(connection_id: int, db: Session = Depends(get_db)):
    """Sesión PPPoE en vivo (Mikrotik) para una conexión ISPCube."""
    connection = db.get(Connection, connection_id)
    if not connection or not connection.pppoe_username:
        raise HTTPException(status_code=404, detail="Conexión sin usuario PPPoE")
    node = db.get(Node, connection.node_id) if connection.node_id else None
    router_ip = node.ip_address if node and node.ip_address else None
    port = int(node.puerto or config.MK_PORT) if node else int(config.MK_PORT)
    pppoe = connection.pppoe_username
    try:
        session = mikrotik.get_session_stats(router_ip, pppoe, port)
    except Exception as exc:  # pragma: no cover
        session = {"active": False, "error": str(exc)}
    consistency = _check_node_consistency(db, pppoe, node, session, router_ip)
    return {"session": session, "consistency": consistency}


@router.get("/{connection_id}/base")
def connection_base(connection_id: int, db: Session = Depends(get_db)):
    """Datos base/SmartOLT en vivo para una conexión ISPCube."""
    connection = db.get(Connection, connection_id)
    if not connection or not connection.pppoe_username:
        raise HTTPException(status_code=404, detail="Conexión sin usuario PPPoE")
    node = db.get(Node, connection.node_id) if connection.node_id else None
    router_ip = node.ip_address if node and node.ip_address else None
    return {"base": consultar_diagnostico(connection.pppoe_username, router_ip)}


@router.get("/by-pppoe/{pppoe}/diagnosis")
def connection_diagnosis_by_pppoe(
    pppoe: str,
    router_ip: Optional[str] = Query(None, description="IP del router Mikrotik elegido (desambiguación)"),
    db: Session = Depends(get_db),
):
    """Diagnóstico en tiempo real para un PPPoE SIN conexión ISPCube (ej. 'agroindustrial1').

    Resuelve el router (router_ip explícito → ppp_secrets → Graylog → None) y
    consulta Mikrotik + OLT + base en paralelo. `connection_id` queda en None.
    `topology` trae el join PPPoE → router → VLAN → OLT desde `olt_uplinks`.
    """
    router_ip, port, rn = _resolve_pppoe_router(db, pppoe, router_ip)
    topology = _resolve_olt_for_pppoe(db, pppoe, router_ip)

    def _mikrotik():
        try:
            # Pasa el RouterNode resuelto para usar sus credenciales propias y su
            # management_ip (no las globales del .env sobre la IP pública).
            return mikrotik.get_session_stats(router_ip, pppoe, port, node=rn)
        except Exception as exc:  # pragma: no cover
            return {"active": False, "error": str(exc)}

    def _ont():
        return _read_ont_live_by_pppoe(db, pppoe)

    def _base():
        return consultar_diagnostico(pppoe, router_ip)

    with ThreadPoolExecutor(max_workers=3) as ex:
        f_session = ex.submit(_mikrotik)
        f_ont = ex.submit(_ont)
        f_base = ex.submit(_base)
        session = f_session.result()
        ont_live = f_ont.result()
        base = f_base.result()

    return {
        "connection_id": None,
        "pppoe_username": pppoe,
        "base": base,
        "session": session,
        "ont_live": ont_live,
        "consistency": None,
        "topology": topology,
    }


@router.get("/by-pppoe/{pppoe}/session")
def connection_session_by_pppoe(
    pppoe: str,
    router_ip: Optional[str] = Query(None, description="IP del router Mikrotik elegido (desambiguación)"),
    db: Session = Depends(get_db),
):
    """Sesión PPPoE en vivo (Mikrotik) para un PPPoE sin conexión ISPCube."""
    r_ip, port, rn = _resolve_pppoe_router(db, pppoe, router_ip)
    try:
        session = mikrotik.get_session_stats(r_ip, pppoe, port, node=rn)
    except Exception as exc:  # pragma: no cover
        session = {"active": False, "error": str(exc)}
    return {"session": session, "consistency": None}


@router.get("/by-pppoe/{pppoe}/base")
def connection_base_by_pppoe(
    pppoe: str,
    router_ip: Optional[str] = Query(None, description="IP del router Mikrotik elegido (desambiguación)"),
    db: Session = Depends(get_db),
):
    """Datos base/SmartOLT en vivo para un PPPoE sin conexión ISPCube."""
    return {"base": consultar_diagnostico(pppoe, router_ip)}


@router.get("/by-pppoe/{pppoe}/ont-live")
def connection_ont_live_by_pppoe(pppoe: str, db: Session = Depends(get_db)):
    """Diagnóstico ONT en vivo para un PPPoE SIN conexión ISPCube."""
    return _read_ont_live_by_pppoe(db, pppoe)


@router.post("/by-pppoe/{pppoe}/resolve")
def resolve_pppoe_on_demand(
    pppoe: str,
    router_ip: Optional[str] = Query(None, description="IP del router Mikrotik elegido (desambiguación)"),
    db: Session = Depends(get_db),
):
    """Fuerza la resolución completa de un PPPoE y refresca `pppoe_resolutions`."""
    topology = _resolve_olt_for_pppoe(db, pppoe, router_ip, force=True)
    return {"pppoe": pppoe, "topology": topology}


@router.get("/{connection_id}/tickets")
def connection_tickets(
    connection_id: int,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Historial completo de tickets de la conexión (paginado simple)."""
    tickets = (
        db.query(Ticket)
        .filter(Ticket.connection_id == connection_id)
        .order_by(Ticket.created_at.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": t.id,
            "subject": t.subject,
            "status": t.status.value if hasattr(t.status, "value") else t.status,
            "priority": t.priority.value if hasattr(t.priority, "value") else t.priority,
            "ticket_type": t.ticket_type.value if hasattr(t.ticket_type, "value") else t.ticket_type,
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t in tickets
    ]


def _resolve_ont_olt(db: Session, connection) -> Optional[dict]:
    """Resuelve serial de ONT y registro OLT para una conexión (sin cruzar fuentes)."""
    conn_id = connection.connection_id if connection else None
    inv = (
        db.query(OntInventory)
        .filter(OntInventory.connection_id == conn_id)
        .order_by(OntInventory.id.desc())
        .first()
    )
    serial = inv.serial_number if inv and inv.serial_number else None

    sub = None
    if not serial and connection is not None and connection.pppoe_username:
        sub = (
            db.query(Subscriber)
            .filter(
                (Subscriber.connection_id == conn_id)
                | (Subscriber.pppoe_username == connection.pppoe_username)
            )
            .filter(Subscriber.sn.isnot(None))
            .first()
        )
        if sub:
            serial = sub.sn

    if not serial:
        return None

    olt = None
    if inv and inv.olt_id:
        olt = db.get(Olt, inv.olt_id)
    if olt is None:
        olt = _olt_from_subscriber(db, sub)

    return {"serial": serial, "olt": olt, "inventory": inv, "subscriber": sub}


def _resolve_ont_olt_by_pppoe(db: Session, pppoe: str) -> Optional[dict]:
    """Resuelve serial/OLT para un PPPoE sin conexión ISPCube (desde `subscribers`)."""
    sub = (
        db.query(Subscriber)
        .filter(Subscriber.pppoe_username == pppoe)
        .filter(Subscriber.sn.isnot(None))
        .first()
    )
    if not sub:
        return None
    inv = db.query(OntInventory).filter(OntInventory.serial_number == sub.sn).first()
    olt = None
    if inv and inv.olt_id:
        olt = db.get(Olt, inv.olt_id)
    if olt is None:
        olt = _olt_from_subscriber(db, sub)
    return {"serial": sub.sn, "olt": olt, "inventory": inv, "subscriber": sub}


def _humanize_delta(td) -> Optional[str]:
    """Convierte un timedelta en `Xd Yh Zm` legible (o None si es negativo)."""
    total = int(td.total_seconds())
    if total < 0:
        return None
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _finalize_ont_live(db: Session, connection, ctx: dict, olt: Olt, data: dict) -> dict:
    """Arma la respuesta del diagnóstico óptico en vivo y persiste el snapshot."""
    onu_state = data.get("onu_state")
    extra = data.get("extra") or {}
    onu_last_up = extra.get("onu_last_up_time")
    onu_uptime = extra.get("onu_uptime")  # override directo (ZTE CLI "Online Duration")
    if onu_uptime is None and onu_last_up:
        try:
            last_up_dt = datetime.strptime(onu_last_up, "%Y-%m-%d %H:%M:%S")
            onu_uptime = _humanize_delta(datetime.now() - last_up_dt)
        except (ValueError, TypeError):
            onu_uptime = None

    # MAC de la ONT (FDB de capa 2): clave para vincular ONT<->PPPoE. Best-effort.
    mac_address = None
    vendor_lower = (olt.vendor or "").strip().lower()
    if data.get("found") and vendor_lower in ("huawei", "zte"):
        try:
            mac_address = lookup_ont_mac(olt, ctx["serial"])
        except Exception:
            mac_address = None

    response = {
        "ok": data.get("found", False),
        "olt": {"id": olt.id, "name": olt.name, "vendor": olt.vendor, "model": olt.model},
        "serial": ctx["serial"],
        "mac_address": mac_address,
        "rx_power_dbm": data.get("rx_power_dbm"),
        "tx_power_dbm": data.get("tx_power_dbm"),
        "onu_state": onu_state,
        "found": data.get("found", False),
        "onu_model": extra.get("onu_model"),
        "onu_description": extra.get("onu_description"),
        "onu_last_up_time": onu_last_up,
        "onu_last_down_time": extra.get("onu_last_down_time"),
        "onu_uptime": onu_uptime,
        "optical_temp_c": extra.get("onu_optical_temp_c"),
    }

    now = datetime.now(timezone.utc)
    try:
        inv = ctx.get("inventory") or (
            db.query(OntInventory).filter(OntInventory.serial_number == ctx["serial"]).first()
        )
        if inv is None:
            inv = OntInventory(
                serial_number=ctx["serial"],
                connection_id=(connection.connection_id if connection else None),
                source="olt_direct",
                first_seen_at=now,
            )
            db.add(inv)
        inv.olt_id = olt.id
        inv.olt_vendor = olt.vendor
        inv.olt_model = olt.model
        inv.ont_model = extra.get("onu_model")
        _merge_location(inv, _location_from_subscriber(ctx.get("subscriber")))
        inv.rx_power_dbm = data.get("rx_power_dbm")
        inv.tx_power_dbm = data.get("tx_power_dbm")
        inv.onu_state = (onu_state or "")[:30] or None
        inv.source = "olt_direct"
        inv.last_seen_at = now
        if data.get("found"):
            inv.last_check_at = now
            inv.last_check_ok = True
        else:
            inv.last_check_ok = False
            inv.last_error = onu_state or "ONT no encontrada en la OLT"
        db.commit()
    except Exception as exc:
        db.rollback()
        response["detail"] = f"Snapshot no guardado: {exc}"

    return response


def _read_ont_live_with_ctx(db: Session, ctx: dict, connection) -> dict:
    """Cuerpo compartido de lectura en vivo (TP-Link CLI / ZTE CLI / SNMP)."""
    olt = ctx.get("olt")
    if olt is None:
        return {"ok": False, "detail": "OLT no resuelta (integrá la OLT en el módulo OLTs)"}
    serial = ctx.get("serial")
    if not serial:
        return {"ok": False, "detail": "Sin serial de ONT para lectura viva"}

    vendor = (olt.vendor or "").strip().lower()

    # TP-Link: CLI (running-config → ubicación → `show ont wan` + `show ont optical-info`).
    if is_tplink(vendor):
        reader = TplinkCliReader(olt)
        try:
            res = reader.read_ont(serial)
        finally:
            reader.close()
        if not res.get("found"):
            return {
                "ok": False,
                "detail": res.get("detail") or "ONT no encontrada en la OLT",
                "olt": {"id": olt.id, "name": olt.name, "vendor": olt.vendor, "model": olt.model},
                "serial": serial,
            }
        data = {
            "found": True,
            "rx_power_dbm": res.get("rx_power_dbm"),
            "tx_power_dbm": res.get("tx_power_dbm"),
            "onu_state": res.get("onu_state"),
            "extra": {
                "onu_model": res.get("onu_model"),
                "onu_optical_temp_c": res.get("optical_temp_c"),
                "onu_description": (res.get("pppoe_user") or "").strip() or None,
            },
        }
        return _finalize_ont_live(db, connection, ctx, olt, data)

    # ZTE: CLI (detail-info → estado/modelo/distancia/uptime; sin potencia óptica).
    if vendor == "zte":
        reader = ZteCliReader(olt)
        try:
            res = reader.read_ont(serial)
        finally:
            reader.close()
        if not res.get("found"):
            return {
                "ok": False,
                "detail": res.get("detail") or "ONT no encontrada en la OLT",
                "olt": {"id": olt.id, "name": olt.name, "vendor": olt.vendor, "model": olt.model},
                "serial": serial,
            }
        data = {
            "found": True,
            "rx_power_dbm": None,
            "tx_power_dbm": None,
            "onu_state": res.get("onu_state"),
            "extra": {
                "onu_model": res.get("onu_model"),
                "onu_last_up_time": res.get("last_up_time"),
                "onu_last_down_time": res.get("last_down_time"),
                "onu_uptime": res.get("uptime"),
            },
        }
        return _finalize_ont_live(db, connection, ctx, olt, data)

    # Huawei / genérico: SNMP data-driven (perfil `olt_snmp_profiles`).
    profile = (
        db.query(OltSnmpProfile)
        .filter(OltSnmpProfile.vendor == vendor, OltSnmpProfile.model == olt.model)
        .first()
    )
    if profile is None:
        profile = (
            db.query(OltSnmpProfile)
            .filter(OltSnmpProfile.vendor == vendor, OltSnmpProfile.model.is_(None))
            .first()
        )
    if profile is None or not profile.oids:
        return {
            "ok": False,
            "detail": "Perfil SNMP no disponible para la OLT (integrá la OLT en el módulo OLTs)",
            "olt": {"id": olt.id, "name": olt.name, "vendor": olt.vendor, "model": olt.model},
            "serial": serial,
        }
    community = decrypt_secret(olt.snmp_community_enc)
    if not community:
        return {
            "ok": False,
            "detail": "Community SNMP no configurada en la OLT",
            "olt": {"id": olt.id, "name": olt.name, "vendor": olt.vendor, "model": olt.model},
            "serial": serial,
        }
    data = SnmpReader(olt.host, community, olt.snmp_version, olt.snmp_port).read_ont(profile.oids, serial)
    return _finalize_ont_live(db, connection, ctx, olt, data)


def _read_ont_live(db: Session, connection) -> dict:
    """Consulta la ONT en vivo directo a la OLT (SNMP o CLI TP-Link) y persiste snapshot."""
    ctx = _resolve_ont_olt(db, connection)
    if not ctx:
        return {"ok": False, "detail": "Sin serial de ONT para esta conexión"}
    return _read_ont_live_with_ctx(db, ctx, connection)


def _persist_ont_from_tplink_pppoe(db: Session, olt: Olt, res: dict) -> Optional[str]:
    """Persiste la ONT descubierta por reverse-lookup PPPoE en una OLT TP-Link. Devuelve el serial."""
    serial = res.get("serial_number")
    if not serial:
        return None
    inv = db.query(OntInventory).filter(OntInventory.serial_number == serial).first()
    if inv is None:
        inv = OntInventory(
            serial_number=serial,
            source="olt_direct",
            olt_id=olt.id,
            olt_vendor=olt.vendor,
            olt_model=olt.model,
            ont_model=res.get("onu_model"),
        )
        inv.port = str(res.get("pon_port")) if res.get("pon_port") is not None else None
        inv.onu_id = str(res.get("onu_id")) if res.get("onu_id") is not None else None
        db.add(inv)
        db.commit()
    return serial


def _tplink_live_result(olt: Olt, res: dict, serial: Optional[str]) -> dict:
    return {
        "ok": True,
        "olt": {"id": olt.id, "name": olt.name, "vendor": olt.vendor, "model": olt.model},
        "serial": serial,
        "mac_address": None,
        "rx_power_dbm": res.get("rx_power_dbm"),
        "tx_power_dbm": res.get("tx_power_dbm"),
        "onu_state": res.get("onu_state"),
        "found": True,
        "onu_model": res.get("onu_model"),
        "onu_description": res.get("pppoe_user") or "",
        "optical_temp_c": res.get("optical_temp_c"),
        "distance_m": res.get("distance_m"),
    }


def _mac_for_pppoe(db: Session, pppoe: str, router_ip: Optional[str] = None) -> Optional[str]:
    """MAC del cliente (last_caller_id) materializada en `pppoe_resolutions`."""
    q = db.query(PppoeResolution.mac_address).filter(PppoeResolution.pppoe_username == pppoe)
    if router_ip:
        q = q.filter(PppoeResolution.router_ip == router_ip)
    row = q.order_by(PppoeResolution.resolved_at.desc()).first()
    return row[0] if row and row[0] else None


def _read_ont_live_by_pppoe(db: Session, pppoe: str) -> dict:
    """Lectura en vivo para un PPPoE sin conexión ISPCube.

    1. Resolución canónica (`_resolve_olt_for_pppoe`) → cosecha el serial on-demand
       (TP-Link incluido) y lo cachea; si trae serial, lectura por serial directa.
    2. Sin serial pero con MAC en OLT TP-Link → BRIDGE on-demand (1 sesión: MAC→PON→única
       BRIDGE del puerto) y lectura óptica por serial.
    3. Fallback SmartOLT (`subscribers`).
    No se escanea la OLT en caliente: el scan TP-Link es O(N) y bloqueaba el diagnóstico.
    """
    # 1. Join canónico (cache-aware; cosecha el serial de la OLT TP-Link on-demand).
    topo = _resolve_olt_for_pppoe(db, pppoe)
    if topo:
        olt = db.get(Olt, topo["olt_id"]) if topo.get("olt_id") else None
        if topo.get("serial_number") and olt is not None:
            return _read_ont_live_with_ctx(
                db,
                {"serial": topo["serial_number"], "olt": olt, "inventory": None, "subscriber": None},
                None,
            )
        # 2. Sin serial pero con MAC en OLT TP-Link → correlación MAC→serial (ROUTER).
        #    BRIDGE (TX-6610) no correlaciona: la MAC aprendida en la VLAN es la del
        #    router del cliente, no la de la ONT (se resuelve por PPPoE Circuit-ID).
        if olt is not None and is_tplink(olt.vendor):
            mac = _mac_for_pppoe(db, pppoe, topo.get("router_ip"))
            if mac:
                from src.olt.ont_harvest import _harvest_tplink_by_mac

                mac12 = re.sub(r"[^0-9a-fA-F]", "", mac).lower()
                hits = _harvest_tplink_by_mac(olt, {mac}, vlan=topo.get("vlan") or 300)
                hit = hits.get(mac12)
                if hit and hit.get("serial_number"):
                    serial = hit["serial_number"]
                    reader2 = TplinkCliReader(olt)
                    try:
                        live = reader2.read_ont(serial)
                    finally:
                        reader2.close()
                    if live.get("found"):
                        _persist_ont_from_tplink_pppoe(db, olt, {**live, **hit})
                        return _tplink_live_result(olt, live, serial)
        # OLT identificada por uplink pero sin serial de ONT para lectura viva.
        return {
            "ok": False,
            "detail": "OLT identificada por uplink pero sin serial de ONT para lectura viva",
            "olt": topo["olt"],
            "vlan": topo.get("vlan"),
            "node_name": topo.get("node_name"),
        }

    # 2. Fallback SmartOLT (subscribers).
    ctx = _resolve_ont_olt_by_pppoe(db, pppoe)
    if ctx:
        return _read_ont_live_with_ctx(db, ctx, None)

    return {"ok": False, "detail": "Sin serial de ONT para este PPPoE (cosecha pendiente; usar 'Actualizar info')"}



@router.get("/{connection_id}/ont-live")
def connection_ont_live(connection_id: int, db: Session = Depends(get_db)):
    """Diagnóstico ONT en vivo directo a la OLT (SNMP data-driven)."""
    connection = db.get(Connection, connection_id)
    if not connection:
        raise HTTPException(status_code=404, detail="Conexión no encontrada")
    return _read_ont_live(db, connection)
