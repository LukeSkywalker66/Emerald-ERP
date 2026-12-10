"""Job: topología OLT ↔ nodo+vlan (`olt_uplinks`) — DESHABILITADO.

La relación router+vlan → OLT es un dato fijo de infraestructura que ahora se
captura MANUALMENTE al alta/edición de cada OLT (módulo OLTs → "Routers de uplink",
tabla `olt_uplinks` con `source='manual'`).

El discovery automático anterior (adyacencia de MAC / intersección de VLANs) quedó
neutralizado: era ruidoso (los VLAN se reutilizan entre routers) y no distinguía
las interfaces de management — las que se usan para acceder a la OLT por
telnet/SNMP — de las patas de tráfico de los uplinks.

Este módulo se conserva únicamente por higiene: `discover_olt_topology` ya no
inserta filas `auto`; solo elimina filas `auto` residuales si las hubiera.
"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from src.celery_app import celery_app
from src.database import SessionLocal
from src.models.olt import OltUplink

logger = logging.getLogger(__name__)


def discover_olt_topology(db: Session) -> dict:
    """Auto-deducción DESHABILITADA: purga filas `auto` residuales y no inserta nada."""
    removed = (
        db.query(OltUplink)
        .filter(OltUplink.source == "auto")
        .delete(synchronize_session=False)
    )
    db.commit()
    logger.info(
        "[OLT topology] Auto-deducción deshabilitada — uplinks manuales como fuente "
        f"de verdad (filas auto eliminadas: {removed})"
    )
    return {"status": "disabled", "removed": removed}


@celery_app.task(name="src.jobs.olt_topology.discover_olt_topology_task", bind=True)
def discover_olt_topology_task(self):
    """Tarea retenida por compatibilidad; ya no se agenda (solo limpia filas auto)."""
    db = SessionLocal()
    try:
        return discover_olt_topology(db)
    except Exception as exc:  # pragma: no cover
        logger.warning(f"[OLT topology] Error en limpieza: {exc}")
        return {"status": "error", "error": str(exc)}
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    db = SessionLocal()
    try:
        print(discover_olt_topology(db))
    finally:
        db.close()
