"""add CONSUMED to serial_items status check

Revision ID: 2026_12_09_001
Revises: 2026_12_02_002
Create Date: 2026-12-09

SerialItemStatus.CONSUMED se agregó al enum Python para tickets internos sin
conexión (bug legacy 1), pero el CHECK constraint `ck_serial_items_status_valid`
de la DB nunca se actualizó. Al cerrar un ticket interno con material serializado
(o al agotar una unidad trazable compuesta en ticket interno), el UPDATE
`serial_items SET status='CONSUMED'` violaba el CHECK y terminaba en un 500.

Esta migración agrega 'CONSUMED' al conjunto permitido por el CHECK.
"""
from typing import Sequence, Union

from alembic import op


revision: str = '2026_12_09_001'
down_revision: Union[str, Sequence[str], None] = '2026_12_02_002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_SERIAL_STATUSES = (
    "NEW",
    "IN_VEHICLE",
    "INSTALLED",
    "DEFECTIVE",
    "DAMAGED",
    "DECOMMISSIONED",
    "SOLD",
    "CONSUMED",
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE serial_items DROP CONSTRAINT IF EXISTS ck_serial_items_status_valid"
    )
    op.execute(
        "ALTER TABLE serial_items ADD CONSTRAINT ck_serial_items_status_valid "
        f"CHECK (status IN ({', '.join(repr(s) for s in _SERIAL_STATUSES)}))"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE serial_items DROP CONSTRAINT IF EXISTS ck_serial_items_status_valid"
    )
    op.execute(
        "ALTER TABLE serial_items ADD CONSTRAINT ck_serial_items_status_valid "
        "CHECK (status IN ('NEW','IN_VEHICLE','INSTALLED','DEFECTIVE','DAMAGED','DECOMMISSIONED','SOLD'))"
    )
