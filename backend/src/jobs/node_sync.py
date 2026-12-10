"""Job Nodos: sondeo de discovery (pools/IPs/interfaces) vía API RouterOS.

- `sync_node_task`: sondeo de un único nodo, disparado al dar de alta.
- `sync_all_nodes_task`: sondeo de todos los nodos habilitados (sync diario).
"""
import logging

from sqlalchemy.orm import Session

from src.celery_app import celery_app
from src.database import SessionLocal
from src.models.node import RouterNode
from src.services.node_sync import apply_discovery, discover_node, get_isp_public_ranges

logger = logging.getLogger(__name__)


def _record_execution(status: str, detail: str) -> None:
    try:
        from src.services.scheduled_task_service import ScheduledTaskService

        db = SessionLocal()
        try:
            ScheduledTaskService.record_execution(
                db,
                "src.jobs.node_sync.sync_all_nodes_task",
                status,
                detail,
            )
        finally:
            db.close()
    except Exception as exc:  # pragma: no cover
        logger.warning(f"No se pudo registrar ejecución en scheduled_tasks: {exc}")


def _sync_one(db: Session, node: RouterNode) -> bool:
    isp_ranges = get_isp_public_ranges(db)
    result = discover_node(node, isp_ranges=isp_ranges)
    apply_discovery(node, result)
    return bool(result["ok"])


@celery_app.task(name="src.jobs.node_sync.sync_node_task", bind=True)
def sync_node_task(self, node_id: int):
    """Sondea un único nodo (se dispara al darlo de alta en Emerald)."""
    db: Session = SessionLocal()
    try:
        node = db.get(RouterNode, node_id)
        if node is None or not node.enabled:
            return {"synced": 0, "failed": 0, "skipped": True}

        ok = _sync_one(db, node)
        db.commit()
        return {"synced": 1 if ok else 0, "failed": 0 if ok else 1, "skipped": False}
    except Exception as exc:
        db.rollback()
        logger.error(f"Error en sync de nodo {node_id}: {exc}")
        raise
    finally:
        db.close()


@celery_app.task(name="src.jobs.node_sync.sync_all_nodes_task", bind=True)
def sync_all_nodes_task(self):
    """Sondea todos los nodos habilitados (sync diario)."""
    db: Session = SessionLocal()
    try:
        nodes = (
            db.query(RouterNode)
            .filter(RouterNode.enabled.is_(True))
            .all()
        )
        synced = 0
        failed = 0
        for node in nodes:
            try:
                if _sync_one(db, node):
                    synced += 1
                else:
                    failed += 1
            except Exception as exc:  # pragma: no cover
                failed += 1
                logger.warning(f"Error sondeando nodo {node.name}: {exc}")

        db.commit()
        _record_execution("success", f"{synced} nodos sondeados, {failed} fallaron")
        return {"synced": synced, "failed": failed}
    except Exception as exc:
        db.rollback()
        logger.error(f"Error en sync de nodos: {exc}")
        _record_execution("failed", str(exc))
        raise
    finally:
        db.close()
