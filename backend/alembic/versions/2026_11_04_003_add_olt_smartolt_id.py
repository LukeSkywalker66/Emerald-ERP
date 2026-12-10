"""add olts.smartolt_olt_id (mapeo SmartOLT → OLT Emerald durante migración)

Revision ID: 2026_11_04_003
Revises: 2026_11_04_002
Create Date: 2026-11-04 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2026_11_04_003'
down_revision: Union[str, Sequence[str], None] = '2026_11_04_002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('olts', sa.Column('smartolt_olt_id', sa.Integer(), nullable=True))
    op.create_index('ix_olts_smartolt_olt_id', 'olts', ['smartolt_olt_id'])


def downgrade() -> None:
    op.drop_index('ix_olts_smartolt_olt_id', table_name='olts')
    op.drop_column('olts', 'smartolt_olt_id')
