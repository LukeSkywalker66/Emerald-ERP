"""disable connection_resolution and ont_harvest jobs by default

Revision ID: 2026_12_10_001
Revises: 2026_12_09_001
Create Date: 2026-12-10

Los jobs `resolve_connections_task` y `harvest_ont_serials_task` se sembraron
activos, pero en producción deben quedar FRENADOS hasta que se integren todas las
OLTs y nodos (y se definan las pruebas TR-069). Se desactivan por defecto; el
operador puede reactivarlos desde Configuración > Scheduled Tasks cuando esté listo.
"""
from typing import Sequence, Union

from alembic import op


revision: str = '2026_12_10_001'
down_revision: Union[str, Sequence[str], None] = '2026_12_09_001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TASKS = (
    "src.jobs.connection_resolution.resolve_connections_task",
    "src.jobs.ont_harvest.harvest_ont_serials_task",
)


def upgrade() -> None:
    op.execute(
        "UPDATE scheduled_tasks SET is_active = false "
        f"WHERE task_name IN ({', '.join(repr(t) for t in _TASKS)})"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE scheduled_tasks SET is_active = true "
        f"WHERE task_name IN ({', '.join(repr(t) for t in _TASKS)})"
    )
