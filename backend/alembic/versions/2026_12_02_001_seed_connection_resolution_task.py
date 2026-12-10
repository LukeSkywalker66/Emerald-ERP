"""seed connection_resolution task in scheduled_tasks

Revision ID: 2026_12_02_001
Revises: 2026_12_01_001
Create Date: 2026-12-02 00:00:00.000000

Registra en `scheduled_tasks` el job `resolve_connections_task` para que aparezca
en la UI de Configuración (Scheduled Tasks) con su log de ejecuciones, igual que
`nightly_sync_task`.
"""
from typing import Sequence, Union

from alembic import op


revision: str = '2026_12_02_001'
down_revision: Union[str, Sequence[str], None] = '2026_12_01_001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO scheduled_tasks
            (task_name, celery_task_path, display_name, description, category,
             cron_expression, is_active, execution_count, is_system_task)
        VALUES
        (
            'src.jobs.connection_resolution.resolve_connections_task',
            'src.jobs.connection_resolution.resolve_connections_task',
            'Resolución de Conexiones',
            'Resuelve cada PPPoE del Mikrotik a su router, OLT, VLAN y serial (identidad propia de Emerald, independiente de ISPCube/SmartOLT). Materializa la tabla pppoe_resolutions. Diario a las 3:45 AM.',
            'sync',
            '45 3 * * *',
            true, 0, false
        )
        ON CONFLICT (task_name) DO NOTHING;
    """)


def downgrade() -> None:
    op.execute(
        "DELETE FROM scheduled_tasks "
        "WHERE task_name = 'src.jobs.connection_resolution.resolve_connections_task';"
    )
