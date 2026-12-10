"""Job CPE: recolección de datos básicos de dispositivos TR-069."""
import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from src.celery_app import celery_app
from src.clients import genieacs
from src.database import SessionLocal
from src.models.cpe import CpeDevice, OntInventory

logger = logging.getLogger(__name__)

# Rutas TR-181 comunes (best-effort; cada vendor puede variar).
_DEVICE_PATHS = [
    "Device.DeviceInfo.Manufacturer",
    "Device.DeviceInfo.ModelName",
    "Device.DeviceInfo.ProductClass",
    "Device.DeviceInfo.SoftwareVersion",
]


def _record_execution(status: str, detail: str) -> None:
    try:
        from src.services.scheduled_task_service import ScheduledTaskService
        from src.database import SessionLocal as ScheduledSessionLocal

        db = ScheduledSessionLocal()
        try:
            ScheduledTaskService.record_execution(
                db,
                "src.jobs.cpe_collection.collect_task",
                status,
                detail,
            )
        finally:
            db.close()
    except Exception as exc:  # pragma: no cover
        logger.warning(f"No se pudo registrar ejecución en scheduled_tasks: {exc}")


def _collect_device(db: Session, ont: OntInventory) -> None:
    dev = genieacs.get_device_by_serial(ont.serial_number)
    if not dev:
        return

    device_id = dev.get("_id")
    dev_info = dev.get("_deviceId") or {}

    row = db.query(CpeDevice).filter(CpeDevice.serial_number == ont.serial_number).first()
    if not row:
        row = CpeDevice(serial_number=ont.serial_number)
        db.add(row)

    row.device_id = device_id
    row.vendor = dev_info.get("_Manufacturer") or ont.ont_vendor
    row.model_name = dev_info.get("_ModelName") or ont.ont_model
    row.product_class = dev_info.get("_ProductClass")
    row.software_version = dev_info.get("_SoftwareVersion")
    row.last_inform = datetime.now(timezone.utc)
    row.online = True
    row.connection_id = ont.connection_id
    row.synced_at = datetime.now(timezone.utc)


@celery_app.task(name="src.jobs.cpe_collection.collect_task", bind=True)
def collect_task(self):
    """Recolecta datos básicos de ONTs con TR-069 habilitado."""
    db: Session = SessionLocal()
    try:
        onts = (
            db.query(OntInventory)
            .filter(OntInventory.tr069_enabled.is_(True))
            .limit(200)
            .all()
        )
        collected = 0
        for ont in onts:
            try:
                _collect_device(db, ont)
                collected += 1
            except Exception as exc:  # pragma: no cover
                logger.warning(f"Error recolectando ONT {ont.serial_number}: {exc}")

        db.commit()
        _record_execution("success", f"{collected} CPEs recolectados")
        return {"collected": collected}
    except Exception as exc:
        db.rollback()
        logger.error(f"Error en cpe collection: {exc}")
        _record_execution("failed", str(exc))
        raise
    finally:
        db.close()
