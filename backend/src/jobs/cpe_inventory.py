"""Job CPE: inventario, clasificación y normalización de ONTs."""
import logging
import os
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from src import config
from src.celery_app import celery_app
from src.database import SessionLocal
from src.models.beholder import Connection, Subscriber
from src.models.cpe import CpeDevice, OntInventory
from src.models.olt import Olt
from src.olt.profiles import resolve_profile, unsupported_profile_exists
from src.olt.smartolt_driver import SmartOltDriver
from src.utils.crypto import decrypt_secret

logger = logging.getLogger(__name__)


def _vendor_from_olt_name(olt_name: str):
    name = (olt_name or "").lower()
    if "huawei" in name or "ma56" in name or "ma58" in name:
        return "Huawei"
    if "zte" in name or "c320" in name or "c300" in name:
        return "ZTE"
    if "nokia" in name or "alcatel" in name:
        return "Nokia"
    return None


def _apply_subscriber_location(row: OntInventory, sub) -> None:
    """Rellena la ubicación canónica (frame/slot/port/onu_id) desde `subscribers`.

    `subscribers.board` es rack/shelf+slot (Huawei '0/1' => frame 0, slot 1;
    ZTE '1/4' => shelf 1, slot 4), `port` el puerto PON y `onu` el id de ONU.
    """
    if not sub:
        return
    board = (sub.board or "").strip()
    if "/" in board:
        frame, slot = [p.strip() or None for p in board.split("/", 1)]
        row.frame = row.frame or frame
        row.slot = row.slot or slot
    elif board:
        row.slot = row.slot or board
    row.port = row.port or ((sub.port or "").strip() or None)
    row.onu_id = row.onu_id or ((sub.onu or "").strip() or None)


def _vendor_from_model(model: str):
    name = (model or "").lower()
    if "hg" in name or "echolife" in name or "huawei" in name or name.startswith("eg"):
        return "Huawei"
    if "f6" in name or "zte" in name:
        return "ZTE"
    if "tp" in name or "tplink" in name or "tp-link" in name or "xz" in name:
        return "TP-Link"
    return None


def _record_execution(status: str, detail: str) -> None:
    try:
        from src.services.scheduled_task_service import ScheduledTaskService
        from src.database import SessionLocal as ScheduledSessionLocal

        db = ScheduledSessionLocal()
        try:
            ScheduledTaskService.record_execution(
                db,
                "src.jobs.cpe_inventory.inventory_task",
                status,
                detail,
            )
        finally:
            db.close()
    except Exception as exc:  # pragma: no cover
        logger.warning(f"No se pudo registrar ejecución en scheduled_tasks: {exc}")


@celery_app.task(name="src.jobs.cpe_inventory.inventory_task", bind=True)
def inventory_task(self):
    """Recorre ONUs (SmartOLT hoy, OLT directo mañana) y clasifica cada ONT."""
    db: Session = SessionLocal()
    try:
        driver = SmartOltDriver()
        onus = driver.list_onus()
        processed = 0

        for onu in onus:
            sn = (onu.get("sn") or "").strip()
            if not sn:
                continue

            sub = db.query(Subscriber).filter(Subscriber.sn == sn).first()
            connection_id = sub.connection_id if sub else None
            olt_vendor = _vendor_from_olt_name(onu.get("olt_name") or (sub.olt_name if sub else None))
            ont_vendor = _vendor_from_model(onu.get("onu_type_id") or (sub.onu_type_id if sub else None))

            profile = None
            if olt_vendor and ont_vendor:
                profile = resolve_profile(db, olt_vendor, None, ont_vendor, None)

            row = db.query(OntInventory).filter(OntInventory.serial_number == sn).first()
            if not row:
                row = OntInventory(serial_number=sn)
                db.add(row)

            row.connection_id = connection_id
            row.olt_vendor = olt_vendor
            row.olt_model = None
            row.ont_vendor = ont_vendor
            row.ont_model = onu.get("onu_type_id")
            row.last_check_at = datetime.now(timezone.utc)
            row.last_error = None
            _apply_subscriber_location(row, sub)

            if olt_vendor and ont_vendor and unsupported_profile_exists(db, olt_vendor, ont_vendor):
                row.tr069_manageable = False
                row.tr069_enabled = False
                row.normalization_status = "unsupported"
            elif profile:
                row.tr069_manageable = True
                row.normalization_status = "pending"
            else:
                row.tr069_manageable = False
                row.tr069_enabled = False
                row.normalization_status = "profile_missing"

            row.last_check_ok = True
            processed += 1

        db.commit()
        _record_execution("success", f"{processed} ONTs procesadas")
        return {"processed": processed}
    except Exception as exc:
        db.rollback()
        logger.error(f"Error en cpe inventory: {exc}")
        _record_execution("failed", str(exc))
        raise
    finally:
        db.close()


def _record_normalize_execution(status: str, detail: str) -> None:
    try:
        from src.services.scheduled_task_service import ScheduledTaskService
        from src.database import SessionLocal as ScheduledSessionLocal

        db = ScheduledSessionLocal()
        try:
            ScheduledTaskService.record_execution(
                db,
                "src.jobs.cpe_inventory.normalize_task",
                status,
                detail,
            )
        finally:
            db.close()
    except Exception as exc:  # pragma: no cover
        logger.warning(f"No se pudo registrar ejecución en scheduled_tasks: {exc}")


@celery_app.task(name="src.jobs.cpe_inventory.normalize_task", bind=True)
def normalize_task(self):
    """Aplica perfiles OMCI `tested` para habilitar TR-069 en ONTs candidatas."""
    # Guard de seguridad: el provisionamiento automático queda DESHABILITADO por
    # defecto. Solo se activa cuando `CPE_NORMALIZE_AUTO_ENABLED=true`, después de
    # validar manualmente toda la matriz OLT×ONT en campo. Mientras tanto, la ONT
    # se provisiona de forma manual/on-demand desde la UI (operador en el loop).
    if os.getenv("CPE_NORMALIZE_AUTO_ENABLED", "false").strip().lower() not in ("1", "true", "yes"):
        _record_normalize_execution(
            "skipped", "provisionamiento automático deshabilitado (CPE_NORMALIZE_AUTO_ENABLED)"
        )
        return {"enabled": 0, "skipped": "auto provisioning disabled"}

    db: Session = SessionLocal()
    try:
        candidates = (
            db.query(OntInventory)
            .filter(
                OntInventory.normalization_status == "pending",
                OntInventory.tr069_manageable.is_(True),
            )
            .limit(100)
            .all()
        )

        enabled = 0
        for ont in candidates:
            if provision_ont_omci(db, ont).get("status"):
                enabled += 1
        db.commit()
        _record_normalize_execution("success", f"{enabled} ONTs habilitadas")
        return {"enabled": enabled}
    except Exception as exc:
        db.rollback()
        logger.error(f"Error en cpe normalize: {exc}")
        _record_normalize_execution("failed", str(exc))
        raise
    finally:
        db.close()


def provision_ont_omci(db: Session, ont: OntInventory) -> dict:
    """Provisiona UNA ONT vía OMCI para habilitar TR-069 (on-demand y batch).

    Devuelve `{"status": bool, "error": str|None, "normalization_status": str}`.
    """
    driver, olt = _resolve_olt_driver(db, ont)
    if driver is None:
        ont.normalization_status = "failed"
        ont.last_error = "OLT no registrada en `olts` (ont.olt_id) o driver no implementado"
        db.commit()
        return {"status": False, "error": ont.last_error, "normalization_status": "failed"}

    olt_vendor = (olt.vendor if olt else ont.olt_vendor) or ""
    olt_model = olt.model if olt else ont.olt_model
    profile = resolve_profile(db, olt_vendor, olt_model, ont.ont_vendor, ont.ont_model)
    if not profile or not profile.omci_template:
        ont.normalization_status = "profile_missing"
        db.commit()
        return {
            "status": False,
            "error": "Sin perfil OMCI `tested` (tr069_supported) para esta combinación",
            "normalization_status": "profile_missing",
        }

    # Config base multivendor (idempotente; solo la aplican drivers que la definen).
    for base_cmd in getattr(driver, "MULTIVENDOR_BASE_COMMANDS", []) or []:
        driver.send_omci("__base__", [{"cmd": base_cmd}])

    runtime = _ont_runtime_params(db, ont, olt)
    commands = []
    for item in profile.omci_template or []:
        if isinstance(item, dict):
            item = dict(item)
            # Runtime (SN/slot/port/id/ACS) gana sobre defaults estáticos del perfil.
            item["params"] = {**(item.get("params") or {}), **runtime}
        commands.append(item)

    result = driver.send_omci(ont.serial_number, commands)
    ont.last_check_at = datetime.now(timezone.utc)
    if result.get("status"):
        ont.tr069_enabled = True
        ont.normalization_status = "enabled"
        ont.last_check_ok = True
        ont.last_error = None
    else:
        ont.normalization_status = "failed"
        ont.last_check_ok = False
        warnings = result.get("warnings") or []
        detail = result.get("error") or (warnings[0].get("error") if warnings else None)
        ont.last_error = detail or "error OMCI"
    db.commit()
    return {
        "status": bool(result.get("status")),
        "error": ont.last_error,
        "normalization_status": ont.normalization_status,
    }


def compute_omci_status(db: Session, ont: Optional[OntInventory], serial: Optional[str]) -> dict:
    """Estado de integración TR-069/OMCI de una ONT para la UI.

    `status`: integrated | provisionable | unsupported | no_profile | unknown.
    """
    serial = serial or (ont.serial_number if ont else None)
    tr069_integrated = False
    if serial:
        tr069_integrated = db.query(CpeDevice).filter(CpeDevice.serial_number == serial).first() is not None
    if tr069_integrated or (ont is not None and ont.tr069_enabled):
        return {
            "status": "integrated", "tr069_integrated": True,
            "omci_provisionable": False, "omci_supported": True,
        }

    olt = db.get(Olt, ont.olt_id) if (ont is not None and ont.olt_id) else None
    olt_vendor = (olt.vendor if olt else (ont.olt_vendor if ont else None)) or ""
    olt_vendor_l = olt_vendor.strip().lower()

    if olt_vendor_l == "tplink":
        return {
            "status": "unsupported", "tr069_integrated": False,
            "omci_provisionable": False, "omci_supported": False,
        }

    if ont is None:
        return {
            "status": "unknown", "tr069_integrated": False,
            "omci_provisionable": False, "omci_supported": olt_vendor_l in ("huawei", "zte"),
        }

    olt_model = olt.model if olt else ont.olt_model
    profile = resolve_profile(db, olt_vendor, olt_model, ont.ont_vendor, ont.ont_model)
    if profile:
        return {
            "status": "provisionable", "tr069_integrated": False,
            "omci_provisionable": True, "omci_supported": True,
        }
    if unsupported_profile_exists(db, olt_vendor, ont.ont_vendor or ""):
        return {
            "status": "unsupported", "tr069_integrated": False,
            "omci_provisionable": False, "omci_supported": False,
        }
    return {
        "status": "no_profile", "tr069_integrated": False,
        "omci_provisionable": False, "omci_supported": olt_vendor_l in ("huawei", "zte"),
    }


def _resolve_olt_driver(db: Session, ont: OntInventory):
    """Devuelve `(driver, olt)` desde `ont.olt_id` (tabla `olts`) con credenciales cifradas."""
    if ont.olt_id:
        olt = db.get(Olt, ont.olt_id)
        if olt and olt.enabled:
            driver = _driver_for(
                olt.vendor,
                olt.host,
                olt.ssh_username,
                olt.ssh_port,
                password=decrypt_secret(olt.ssh_password_enc),
                omci_mode=olt.omci_mode,
                telnet={
                    "port": olt.telnet_port,
                    "username": olt.telnet_username,
                    "password": decrypt_secret(olt.telnet_password_enc),
                },
                method=olt.access_method,
            )
            return driver, olt

    # Fallback de migración (dev): variables de entorno legadas.
    host = os.getenv("OLT_SSH_HOST")
    if host and ont.olt_vendor:
        driver = _driver_for(
            ont.olt_vendor,
            host,
            os.getenv("OLT_SSH_USERNAME"),
            int(os.getenv("OLT_SSH_PORT", "22")),
            omci_mode=os.getenv("OLT_OMCI_MODE", "vendor"),
        )
        return driver, None
    return None, None


def _ont_runtime_params(db: Session, ont: OntInventory, olt: Optional[Olt]) -> dict:
    """Parámetros por ONT para renderizar la plantilla OMCI (los placeholders)."""
    pppoe = None
    if ont.connection_id:
        conn = db.get(Connection, ont.connection_id)
        pppoe = conn.pppoe_username if conn else None

    params = {
        "sn": ont.serial_number or "",
        "slot": ont.slot or "0",
        "port": ont.port or "0",
        "id": ont.onu_id or "0",
        "type": ont.ont_model or "",
        "pppoe": pppoe or ont.serial_number or "",
        "acs_url": config.GENIEACS_CWMP_URL or "",
        "acs_user": config.GENIEACS_ACS_USER or "",
        "acs_pass": config.GENIEACS_ACS_PASSWORD or "",
    }
    if olt is not None:
        if olt.data_vlan:
            params["data_vlan"] = str(olt.data_vlan)
        params["mgmt_vlan"] = "150"  # TODO: mover a configuración por OLT
    return params


def _driver_for(
    olt_vendor: str,
    host: str,
    username,
    port: int,
    password=None,
    omci_mode: str = "vendor",
    telnet: Optional[dict] = None,
    method: str = "auto",
):
    vendor = (olt_vendor or "").lower()
    if vendor == "huawei":
        from src.olt.huawei_ssh_driver import HuaweiSshDriver
        return HuaweiSshDriver(
            host, username=username, port=port, omci_mode=omci_mode,
            password=password, telnet=telnet, method=method,
        )
    if vendor == "zte":
        from src.olt.zte_ssh_driver import ZteSshDriver
        return ZteSshDriver(
            host, username=username, port=port, omci_mode=omci_mode,
            password=password, telnet=telnet, method=method,
        )
    return None
