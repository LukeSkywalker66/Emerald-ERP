"""seed ont_harvest task in scheduled_tasks

Revision ID: 2026_12_02_002
Revises: 2026_12_02_001
Create Date: 2026-12-02 00:00:00.000000

Registra en `scheduled_tasks` el job `harvest_ont_serials_task` (cosecha de seriales
de ONTs) para que aparezca en la UI de Configuración (Scheduled Tasks) con su log de
ejecuciones, igual que `resolve_connections_task`.
"""
from typing import Sequence, Union

from alembic import op


revision: str = '2026_12_02_002'
down_revision: Union[str, Sequence[str], None] = '2026_12_02_001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO scheduled_tasks
            (task_name, celery_task_path, display_name, description, category,
             cron_expression, is_active, execution_count, is_system_task)
        VALUES
        (
            'src.jobs.ont_harvest.harvest_ont_serials_task',
            'src.jobs.ont_harvest.harvest_ont_serials_task',
            'Cosecha de Seriales ONT',
            'Cosecha el serial y modelo de las ONTs desde las OLTs (ZTE/Huawei por MAC→FDB, TP-Link por running-config + show ont wan) y los escribe en pppoe_resolutions, sin depender de SmartOLT. Diario a las 4:15 AM.',
            'sync',
            '15 4 * * *',
            true, 0, false
        )
        ON CONFLICT (task_name) DO NOTHING;
    """)


def downgrade() -> None:
    op.execute(
        "DELETE FROM scheduled_tasks "
        "WHERE task_name = 'src.jobs.ont_harvest.harvest_ont_serials_task';"
    )
