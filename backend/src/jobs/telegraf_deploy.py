"""Job Telegraf: renderiza y publica el middleware de netflow por pools.

Se ejecuta en el sync nocturno (después del sondeo de nodos) y bajo demanda vía
endpoint. El render usa el inventario `router_nodes` (pools + identidades) y el
deploy es atómico con validación `telegraf --test` + `systemctl reload`.
"""
import logging

from sqlalchemy.orm import Session

from src.celery_app import celery_app
from src.database import SessionLocal
from src.models.node import RouterNode
from src.services.logserver import deploy_config
from src.services.telegraf_render import render_config

logger = logging.getLogger(__name__)


def _record_execution(status: str, detail: str) -> None:
    try:
        from src.services.scheduled_task_service import ScheduledTaskService

        db = SessionLocal()
        try:
            ScheduledTaskService.record_execution(
                db,
                "src.jobs.telegraf_deploy.deploy_telegraf_task",
                status,
                detail,
            )
        finally:
            db.close()
    except Exception as exc:  # pragma: no cover
        logger.warning(f"No se pudo registrar ejecución en scheduled_tasks: {exc}")


@celery_app.task(name="src.jobs.telegraf_deploy.deploy_telegraf_task", bind=True)
def deploy_telegraf_task(self):
    """Renderiza el config desde el inventario y lo publica en el log server."""
    db: Session = SessionLocal()
    try:
        nodes = db.query(RouterNode).filter(RouterNode.enabled.is_(True)).all()
        content = render_config(nodes)
        routers = len(nodes)
    finally:
        db.close()

    result = deploy_config(content)
    result["routers"] = routers

    _record_execution(
        "success" if result["ok"] else "failed",
        result.get("detail", "")[:500],
    )
    return {"ok": result["ok"], "detail": result.get("detail", "")[:500], "routers": routers}
