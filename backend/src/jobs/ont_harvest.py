"""Job Celery: cosecha de seriales/modelo de ONTs hacia `pppoe_resolutions`.

Recorre las filas resueltas (`olt_id` no nulo) con serial pendiente y cosecha el serial
desde la OLT (ZTE/Huawei por MAC→FDB, TP-Link por running-config + `show ont wan`).
Corre como job dedicado y registra su ejecución en `scheduled_tasks` (UI de Configuración)
para poder seguirlo sin abrir los fuentes de producción.
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict

from src.celery_app import celery_app
from src.database import SessionLocal
from src.models.beholder import Connection
from src.models.connection_resolution import PppoeResolution
from src.models.node import RouterNode
from src.models.olt import Olt, OltUplink
from src.olt.ont_harvest import harvest_olt

logger = logging.getLogger(__name__)


def harvest_all(db, limit: int | None = None) -> dict:
    """Cosecha seriales para todas las filas resueltas con serial pendiente.

    Commitea OLT por OLT: si una OLT falla o se cuelga, el progreso de las anteriores
    queda persistido (la corrida no se pierde entera). Es el patrón estable para un
    job nocturno que toca equipos de producción.
    """
    q = db.query(PppoeResolution).filter(
        PppoeResolution.olt_id.isnot(None),
        (PppoeResolution.serial_number.is_(None)) | (PppoeResolution.serial_number == ""),
    )
    if limit:
        q = q.limit(limit)
    rows = q.all()
    by_olt: dict = defaultdict(list)
    for r in rows:
        by_olt[r.olt_id].append(r)

    vlans_by_olt: dict = defaultdict(list)
    for u in db.query(OltUplink).filter(OltUplink.source == "manual").all():
        if u.vlan is not None:
            vlans_by_olt[u.olt_id].append(u.vlan)

    stats = {
        "olts": 0,
        "matched": 0,
        "pending_rows": len(rows),
        "failed_olts": 0,
        "skipped_disabled": 0,
        "details": [],
    }
    for olt_id, olt_rows in by_olt.items():
        olt = db.get(Olt, olt_id)
        if olt is None or not olt.enabled:
            stats["skipped_disabled"] += 1
            continue
        t0 = time.monotonic()
        try:
            res = harvest_olt(olt, olt_rows, vlans_by_olt.get(olt_id, []))
            db.commit()  # commit por OLT: progreso incremental
            stats["matched"] += res["matched"]
            stats["olts"] += 1
            detail = f"{olt.name}: {res['matched']} seriales en {time.monotonic() - t0:.1f}s"
            stats["details"].append(detail)
            logger.info("Cosecha OLT %s", detail)
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            stats["failed_olts"] += 1
            logger.warning("Cosecha falló para OLT %s: %s", olt.name, exc)
    return stats


def _record_execution(status: str, detail: str) -> None:
    try:
        from src.services.scheduled_task_service import ScheduledTaskService

        db = SessionLocal()
        try:
            ScheduledTaskService.record_execution(
                db,
                "src.jobs.ont_harvest.harvest_ont_serials_task",
                status,
                detail,
            )
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("No se pudo registrar ejecución en scheduled_tasks: %s", exc)


@celery_app.task(name="src.jobs.ont_harvest.harvest_ont_serials_task", bind=True)
def harvest_ont_serials_task(self):
    """Cosecha seriales de ONTs (ZTE/Huawei/TP-Link) y actualiza `pppoe_resolutions`."""
    db = SessionLocal()
    try:
        result = harvest_all(db)
        breakdown = "; ".join(result.get("details") or []) or "sin detalle"
        _record_execution(
            "success",
            f"{result['matched']} seriales en {result['olts']} OLTs "
            f"(pendientes {result['pending_rows']}, fallidas {result['failed_olts']}, "
            f"deshabilitadas {result['skipped_disabled']}) | {breakdown}",
        )
        return result
    except Exception as exc:
        db.rollback()
        logger.error("Error en ont_harvest: %s", exc)
        _record_execution("failed", str(exc)[:2000])
        raise
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    db = SessionLocal()
    try:
        print(harvest_all(db))
    finally:
        db.close()
