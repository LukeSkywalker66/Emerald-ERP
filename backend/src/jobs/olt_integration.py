"""Job Celery: integración automática de OLTs (onboarding)."""
from src.celery_app import celery_app
from src.database import SessionLocal
from src.olt.integration import run_integration


@celery_app.task(name="src.jobs.olt_integration.integrate_olt_task")
def integrate_olt_task(olt_id: int, run_id: int, provision_snmp: bool, community: str) -> None:
    """Ejecuta el pipeline de integración en background y persiste los pasos.

    La vinculación router+vlan→OLT (olt_uplinks) es un dato fijo que se captura
    manualmente en el alta/edición de la OLT; no se deduce aquí automáticamente.
    """
    db = SessionLocal()
    try:
        run_integration(db, olt_id, run_id, provision_snmp, community)
    finally:
        db.close()
