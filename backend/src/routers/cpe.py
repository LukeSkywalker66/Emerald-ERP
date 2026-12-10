"""Router del módulo CPE/TR-069 (lectura y escritura remota)."""
import time
from datetime import datetime, timezone
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.clients import genieacs
from src.core.security import get_current_user
from src.database import get_db
from src.models.cpe import (
    CpeDevice,
    CpeHost,
    CpeLanPort,
    CpeOperation,
    CpeWifiStatus,
    OntInventory,
)
from src.models.user import User
from src.models.beholder import Connection, Subscriber
from src.services import tr069_deep

router = APIRouter(tags=["CPE"])


class WifiUpdate(BaseModel):
    ssid_2g: Optional[str] = None
    ssid_5g: Optional[str] = None
    psk_2g: Optional[str] = None
    psk_5g: Optional[str] = None


class OntActionRequest(BaseModel):
    """Acción de escritura sobre la ONT, siempre bajo un ticket."""

    action: str = Field(..., description="Acción a ejecutar (set_ssid, set_wlan_password, ...)")
    payload: dict[str, Any] = Field(default_factory=dict, description="Parámetros de la acción")
    ticket_id: int = Field(..., description="Ticket que referencia el cambio (obligatorio)")


class OntActionBatchRequest(BaseModel):
    """Cola de acciones sobre la ONT, ejecutadas al final en una sola operación."""

    actions: List[dict[str, Any]] = Field(..., description="Lista de {action, payload}")
    ticket_id: int = Field(..., description="Ticket que referencia los cambios (obligatorio)")


# Rutas TR-181 best-effort. Las rutas reales por vendor/modelo se resuelven vía
# `cpe_parameter_profiles` (data-driven); este mapa es el default de referencia.
_TR181_PATHS = {
    "ssid_2g": "Device.WiFi.SSID.1.SSID",
    "ssid_5g": "Device.WiFi.SSID.2.SSID",
    "psk_2g": "Device.WiFi.AccessPoint.1.Security.PreSharedKey.1.PreSharedKey",
    "psk_5g": "Device.WiFi.AccessPoint.2.Security.PreSharedKey.1.PreSharedKey",
    "channel_2g": "Device.WiFi.Radio.1.Channel",
    "channel_5g": "Device.WiFi.Radio.2.Channel",
    "channel_width_2g": "Device.WiFi.Radio.1.OperatingChannelBandwidth",
    "channel_width_5g": "Device.WiFi.Radio.2.OperatingChannelBandwidth",
    "lease_time": "Device.DHCPv4.Server.Pool.1.LeaseTime",
    "wan_vlan": "Device.WANDevice.1.WANConnectionDevice.1.WANIPConnection.1.X_CU_VLAN",
    "wan_user": "Device.PPP.Interface.1.Username",
    "wan_password": "Device.PPP.Interface.1.Password",
    "remote_access": "Device.ManagementServer.X_CU_RemoteAccess",
}


def _build_action_values(action: str, payload: dict) -> dict[str, Any]:
    """Convierte una acción + payload en un dict {tr181_path: value}."""
    if action == "set_ssid":
        band = str(payload.get("band", "2g")).lower()
        key = f"ssid_{band}"
        return {_TR181_PATHS[key]: payload["ssid"]}
    if action == "set_wlan_password":
        band = str(payload.get("band", "2g")).lower()
        key = f"psk_{band}"
        return {_TR181_PATHS[key]: payload["password"]}
    if action == "set_lan_port":
        idx = int(payload.get("port_index", 1))
        enabled = bool(payload.get("enabled"))
        return {f"Device.Ethernet.Interface.{idx}.Enable": enabled}
    if action == "set_wifi_channel":
        band = str(payload.get("band", "2g")).lower()
        out = {_TR181_PATHS[f"channel_{band}"]: int(payload["channel"])}
        if payload.get("channel_width") is not None:
            out[_TR181_PATHS[f"channel_width_{band}"]] = str(payload["channel_width"])
        return out
    if action == "block_mac":
        mac = str(payload["mac"])
        blocked = bool(payload.get("blocked", True))
        # Best-effort: control por MAC en DHCP (vendor-dependiente).
        return {f"Device.DHCPv4.Server.Pool.1.X_CU_MACFilter.{mac}": blocked}
    if action == "set_lease_time":
        return {_TR181_PATHS["lease_time"]: int(payload["lease_time"])}
    if action == "set_wan_vlan":
        return {_TR181_PATHS["wan_vlan"]: int(payload["vlan"])}
    if action == "set_wan_user":
        return {_TR181_PATHS["wan_user"]: str(payload["username"])}
    if action == "set_wan_password":
        return {_TR181_PATHS["wan_password"]: str(payload["password"])}
    if action == "enable_remote_access":
        return {_TR181_PATHS["remote_access"]: bool(payload.get("enabled"))}
    raise HTTPException(status_code=400, detail=f"Acción no soportada: {action}")


def _masked(payload: dict) -> dict:
    out = dict(payload)
    for key in ("password", "psk", "psk_2g", "psk_5g"):
        if key in out and isinstance(out[key], str) and len(out[key]) > 2:
            out[key] = "••••" + out[key][-2:]
    return out


@router.get("/connections/{connection_id}")
def get_connection_device_summary(connection_id: int, db: Session = Depends(get_db)):
    """Resumen del dispositivo TR-069 de una conexión (ONT + estado de normalización)."""
    ont = db.query(OntInventory).filter(OntInventory.connection_id == connection_id).first()
    device = db.query(CpeDevice).filter(CpeDevice.connection_id == connection_id).first()

    return {
        "connection_id": connection_id,
        "ont": {
            "serial_number": ont.serial_number if ont else None,
            "olt_vendor": ont.olt_vendor if ont else None,
            "ont_vendor": ont.ont_vendor if ont else None,
            "ont_model": ont.ont_model if ont else None,
            "tr069_manageable": ont.tr069_manageable if ont else False,
            "tr069_enabled": ont.tr069_enabled if ont else False,
            "normalization_status": ont.normalization_status if ont else "pending",
            "last_check_at": ont.last_check_at.isoformat() if ont and ont.last_check_at else None,
        },
        "device": (
            {
                "serial_number": device.serial_number,
                "vendor": device.vendor,
                "model_name": device.model_name,
                "software_version": device.software_version,
                "online": device.online,
                "last_inform": device.last_inform.isoformat() if device.last_inform else None,
            }
            if device
            else None
        ),
    }


def _resolve_tr069_context(db: Session, connection_id: int) -> dict:
    """Resuelve pppoe y serial de ONT para una conexión (sin cruzar fuentes)."""
    conn = db.get(Connection, connection_id)
    pppoe = conn.pppoe_username if conn else None
    ont = db.query(OntInventory).filter(OntInventory.connection_id == connection_id).first()
    serial = ont.serial_number if ont and ont.serial_number else None
    if not serial and conn:
        sub = (
            db.query(Subscriber)
            .filter(
                (Subscriber.connection_id == connection_id)
                | (Subscriber.pppoe_username == conn.pppoe_username)
            )
            .filter(Subscriber.sn.isnot(None))
            .first()
        )
        if sub:
            serial = sub.sn
    return {"connection": conn, "pppoe": pppoe, "serial": serial}


def _wifi_from_ssids(ssids: Optional[list]) -> dict:
    """Compat: deriva el bloque `wifi` desde la lista de SSIDs parseada."""
    w = {
        "ssid_2g": None, "ssid_5g": None,
        "channel_2g": None, "channel_5g": None,
        "enabled_2g": None, "enabled_5g": None,
    }
    for s in ssids or []:
        if s.get("band") == "2.4":
            w["ssid_2g"] = s.get("ssid")
            w["channel_2g"] = s.get("channel")
            w["enabled_2g"] = s.get("enabled")
        elif s.get("band") == "5":
            w["ssid_5g"] = s.get("ssid")
            w["channel_5g"] = s.get("channel")
            w["enabled_5g"] = s.get("enabled")
    return w


@router.get("/connections/{connection_id}/tr069")
def get_connection_tr069(connection_id: int, db: Session = Depends(get_db)):
    """Consulta profunda TR-069 (GenieACS en vivo + caché): device, SSIDs y hosts."""
    ctx = _resolve_tr069_context(db, connection_id)
    dev, deep = tr069_deep.fetch_deep(ctx["pppoe"], ctx["serial"])
    if dev and ctx["serial"]:
        try:
            tr069_deep.persist_deep(db, connection_id, ctx["serial"], deep)
        except Exception:
            db.rollback()

    lan_ports = (
        db.query(CpeLanPort)
        .filter(CpeLanPort.connection_id == connection_id)
        .order_by(CpeLanPort.port_index.asc())
        .all()
    )

    return {
        "connection_id": connection_id,
        "device": deep.get("device"),
        "ssids": deep.get("ssids") or [],
        "hosts": deep.get("hosts") or [],
        "has_rssi": bool(deep.get("has_rssi")),
        "wifi": _wifi_from_ssids(deep.get("ssids")),
        "lan_ports": [
            {
                "port_index": p.port_index,
                "admin_status": p.admin_status,
                "link_status": p.link_status,
                "speed": p.speed,
                "duplex": p.duplex,
            }
            for p in lan_ports
        ],
    }


@router.post("/connections/{connection_id}/tr069/refresh")
def refresh_connection_tr069(connection_id: int, db: Session = Depends(get_db)):
    """Consulta profunda en caliente: fuerza al CPE a re-informar el subtree LAN.

    Replica la acción "actualizar" de la UI de GenieACS: dispara `refreshObject`
    (y `getParameterValues` de refuerzo) con connection request, y espera a que el
    CPE re-informe (cambia `_lastInform`) antes de releer. No se fía del caché.
    """
    ctx = _resolve_tr069_context(db, connection_id)
    dev = genieacs.get_device_for_connection(ctx["pppoe"], ctx["serial"])
    if not dev:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado en GenieACS")

    device_id = dev.get("_id")
    baseline_inform = dev.get("_lastInform")

    # Optimización: encolamos todos los refreshObject por instancia SIN
    # connection_request (rápido, no dispara inform cada uno) y al final un
    # único getParameterValues con connection_request ejecuta toda la cola junta.
    host_idxs = tr069_deep.host_indices(dev)
    wlan_idxs = tr069_deep.wlan_indices(dev)

    for idx in host_idxs:
        try:
            genieacs.refresh_object(
                device_id,
                f"InternetGatewayDevice.LANDevice.1.Hosts.Host.{idx}",
                connection_request=False,
            )
        except Exception:
            pass
    for idx in wlan_idxs:
        try:
            genieacs.refresh_object(
                device_id,
                f"InternetGatewayDevice.LANDevice.1.WLANConfiguration.{idx}",
                connection_request=False,
            )
        except Exception:
            pass

    # Un solo disparador: ejecuta la cola junta (un único connection request).
    try:
        paths = [
            f"InternetGatewayDevice.LANDevice.1.Hosts.Host.{idx}."
            for idx in host_idxs
        ]
        if paths:
            genieacs.get_parameter_values(device_id, paths, connection_request=True)
        else:
            # Sin hosts aún: refrescamos la tabla completa para que el CPE las
            # declare, con un solo connection request.
            genieacs.refresh_object(
                device_id,
                "InternetGatewayDevice.LANDevice.1.Hosts.",
                connection_request=True,
            )
    except Exception:
        pass

    # Esperar el roundtrip TR-069: el CPE re-informa y `_lastInform` cambia.
    deadline = time.time() + 45
    while time.time() < deadline:
        time.sleep(2)
        dev = genieacs.get_device_for_connection(ctx["pppoe"], ctx["serial"])
        if dev and dev.get("_lastInform") and dev.get("_lastInform") != baseline_inform:
            break

    if not dev:
        dev = genieacs.get_device_for_connection(ctx["pppoe"], ctx["serial"])
    if not dev:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado en GenieACS")

    deep = tr069_deep.parse_deep(dev)
    if ctx["serial"]:
        try:
            tr069_deep.persist_deep(db, connection_id, ctx["serial"], deep)
        except Exception:
            db.rollback()

    return {
        "connection_id": connection_id,
        "device": deep.get("device"),
        "ssids": deep.get("ssids") or [],
        "hosts": deep.get("hosts") or [],
        "has_rssi": bool(deep.get("has_rssi")),
        "wifi": _wifi_from_ssids(deep.get("ssids")),
        "lan_ports": [],
    }


@router.get("/connections/{connection_id}/reachability")
def connection_reachability(connection_id: int, db: Session = Depends(get_db)):
    """Check de llegada TR-069: decide remoto vs visita."""
    ont = db.query(OntInventory).filter(OntInventory.connection_id == connection_id).first()
    device = db.query(CpeDevice).filter(CpeDevice.connection_id == connection_id).first()
    manageable = bool(ont and ont.tr069_manageable and ont.tr069_enabled)
    online = bool(device and device.online)
    return {
        "connection_id": connection_id,
        "manageable": manageable,
        "online": online,
        "remote_capable": manageable and online,
    }


@router.post("/connections/{connection_id}/refresh")
def refresh_connection_device(connection_id: int, db: Session = Depends(get_db)):
    """Reconsulta online del dispositivo TR-069 de una conexión."""
    ont = db.query(OntInventory).filter(OntInventory.connection_id == connection_id).first()
    if not ont:
        raise HTTPException(status_code=404, detail="ONT no registrada para esta conexión")

    dev = genieacs.get_device_by_serial(ont.serial_number)
    online = dev is not None

    if dev:
        dev_info = dev.get("_deviceId") or {}
        row = db.query(CpeDevice).filter(CpeDevice.serial_number == ont.serial_number).first()
        if not row:
            row = CpeDevice(serial_number=ont.serial_number)
            db.add(row)
        row.device_id = dev.get("_id")
        row.vendor = dev_info.get("_Manufacturer") or ont.ont_vendor
        row.model_name = dev_info.get("_ModelName") or ont.ont_model
        row.product_class = dev_info.get("_ProductClass")
        row.software_version = dev_info.get("_SoftwareVersion")
        row.last_inform = datetime.now(timezone.utc)
        row.online = True
        row.connection_id = connection_id
        row.synced_at = datetime.now(timezone.utc)
        db.commit()

    return {"connection_id": connection_id, "online": online, "serial_number": ont.serial_number}


@router.post("/connections/{connection_id}/actions")
def run_ont_action(
    connection_id: int,
    payload: OntActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Ejecuta una acción de escritura sobre la ONT (siempre bajo ticket)."""
    ont = db.query(OntInventory).filter(OntInventory.connection_id == connection_id).first()
    if not ont or not ont.tr069_enabled:
        raise HTTPException(status_code=409, detail="ONT no administrable vía TR-069")

    device = db.query(CpeDevice).filter(CpeDevice.connection_id == connection_id).first()
    if not device or not device.device_id:
        raise HTTPException(status_code=409, detail="CPE sin registro TR-069")

    operation = CpeOperation(
        connection_id=connection_id,
        serial_number=ont.serial_number,
        operation_type=payload.action.upper(),
        payload_after=_masked(payload.payload) or None,
        status="PENDING",
        ticket_id=payload.ticket_id,
        user_id=current_user.id,
    )
    db.add(operation)
    db.flush()

    try:
        if payload.action == "reboot":
            task = genieacs.reboot(device.device_id)
        else:
            values = _build_action_values(payload.action, payload.payload)
            task = genieacs.set_parameters(device.device_id, values, connection_request=True)

        if task:
            operation.genieacs_task_id = task.get("_id") or task.get("id")
            operation.status = "SUCCESS"
        else:
            operation.status = "FAILED"
            operation.error = "GenieACS no devolvió tarea"
    except Exception as exc:
        operation.status = "FAILED"
        operation.error = str(exc)
    db.commit()

    return {
        "connection_id": connection_id,
        "action": payload.action,
        "status": operation.status,
        "genieacs_task_id": operation.genieacs_task_id,
        "ticket_id": payload.ticket_id,
    }


@router.post("/connections/{connection_id}/actions/batch")
def run_ont_action_batch(
    connection_id: int,
    payload: OntActionBatchRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Ejecuta una cola de acciones sobre la ONT (una sola operación, bajo ticket)."""
    ont = db.query(OntInventory).filter(OntInventory.connection_id == connection_id).first()
    if not ont or not ont.tr069_enabled:
        raise HTTPException(status_code=409, detail="ONT no administrable vía TR-069")

    device = db.query(CpeDevice).filter(CpeDevice.connection_id == connection_id).first()
    if not device or not device.device_id:
        raise HTTPException(status_code=409, detail="CPE sin registro TR-069")

    values: dict[str, Any] = {}
    op_types: list[str] = []
    masked: list[dict] = []
    do_reboot = False

    for item in payload.actions:
        action = str(item.get("action") or "")
        p = item.get("payload") or {}
        if action == "reboot":
            do_reboot = True
            op_types.append("reboot")
            continue
        values.update(_build_action_values(action, p))
        op_types.append(action.upper())
        masked.append(_masked(p))

    operation = CpeOperation(
        connection_id=connection_id,
        serial_number=ont.serial_number,
        operation_type=",".join(op_types) or "BATCH",
        payload_after=masked or None,
        status="PENDING",
        ticket_id=payload.ticket_id,
        user_id=current_user.id,
    )
    db.add(operation)
    db.flush()

    try:
        task = None
        if values:
            task = genieacs.set_parameters(device.device_id, values, connection_request=True)
        if do_reboot:
            task = genieacs.reboot(device.device_id) or task
        if task:
            operation.genieacs_task_id = task.get("_id") or task.get("id")
            operation.status = "SUCCESS"
        else:
            operation.status = "FAILED"
            operation.error = "GenieACS no devolvió tarea"
    except Exception as exc:
        operation.status = "FAILED"
        operation.error = str(exc)
    db.commit()

    return {
        "connection_id": connection_id,
        "operations": op_types,
        "status": operation.status,
        "genieacs_task_id": operation.genieacs_task_id,
        "ticket_id": payload.ticket_id,
    }


@router.patch("/connections/{connection_id}/wifi")
def update_connection_wifi(
    connection_id: int,
    payload: WifiUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Cambio de clave WiFi remoto vía GenieACS (tarea async + registro). [compat]"""
    ont = db.query(OntInventory).filter(OntInventory.connection_id == connection_id).first()
    if not ont or not ont.tr069_enabled:
        raise HTTPException(status_code=409, detail="ONT no administrable vía TR-069")

    device = db.query(CpeDevice).filter(CpeDevice.connection_id == connection_id).first()
    if not device or not device.device_id:
        raise HTTPException(status_code=409, detail="CPE sin registro TR-069")

    values = {}
    masked = {}
    for key, value in payload.model_dump().items():
        if value is not None:
            path = _TR181_PATHS.get(key)
            if path:
                values[path] = value
                masked[key] = ("••••" + value[-2:]) if key.startswith("psk") and len(value) > 2 else value

    operation = CpeOperation(
        connection_id=connection_id,
        serial_number=ont.serial_number,
        operation_type="SET_PSK" if any(k.startswith("psk") for k in masked) else "SET_SSID",
        payload_after=masked or None,
        status="PENDING",
        user_id=current_user.id,
    )
    db.add(operation)
    db.flush()

    task = genieacs.set_parameters(device.device_id, values, connection_request=True)
    if task:
        operation.genieacs_task_id = task.get("_id") or task.get("id")
        operation.status = "SUCCESS"
    else:
        operation.status = "FAILED"
        operation.error = "GenieACS no devolvió tarea"
    db.commit()

    return {
        "connection_id": connection_id,
        "status": operation.status,
        "genieacs_task_id": operation.genieacs_task_id,
    }


@router.get("/inventory")
def list_ont_inventory(
    status_filter: Optional[str] = Query(None, alias="status"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """Listado del estado de normalización de ONTs."""
    query = db.query(OntInventory)
    if status_filter:
        query = query.filter(OntInventory.normalization_status == status_filter)
    total = query.count()
    rows = query.order_by(OntInventory.serial_number.asc()).offset(offset).limit(limit).all()

    return {
        "items": [
            {
                "id": r.id,
                "connection_id": r.connection_id,
                "serial_number": r.serial_number,
                "olt_vendor": r.olt_vendor,
                "ont_vendor": r.ont_vendor,
                "ont_model": r.ont_model,
                "tr069_manageable": r.tr069_manageable,
                "tr069_enabled": r.tr069_enabled,
                "normalization_status": r.normalization_status,
                "last_check_at": r.last_check_at.isoformat() if r.last_check_at else None,
            }
            for r in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }
