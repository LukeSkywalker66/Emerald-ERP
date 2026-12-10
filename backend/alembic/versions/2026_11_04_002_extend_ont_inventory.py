"""extend ont_inventory: registro canónico ONT Emerald (acceso directo OLT)

Revision ID: 2026_11_04_002
Revises: 2026_11_04_001
Create Date: 2026-11-04 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2026_11_04_002'
down_revision: Union[str, Sequence[str], None] = '2026_11_04_001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('ont_inventory', sa.Column('olt_id', sa.Integer(), sa.ForeignKey('olts.id', ondelete='SET NULL'), nullable=True))
    op.add_column('ont_inventory', sa.Column('frame', sa.String(20), nullable=True))
    op.add_column('ont_inventory', sa.Column('slot', sa.String(20), nullable=True))
    op.add_column('ont_inventory', sa.Column('port', sa.String(20), nullable=True))
    op.add_column('ont_inventory', sa.Column('onu_id', sa.String(20), nullable=True))
    op.add_column('ont_inventory', sa.Column('rx_power_dbm', sa.Float(), nullable=True))
    op.add_column('ont_inventory', sa.Column('tx_power_dbm', sa.Float(), nullable=True))
    op.add_column('ont_inventory', sa.Column('onu_state', sa.String(30), nullable=True))
    op.add_column('ont_inventory', sa.Column('source', sa.String(20), nullable=True, server_default='smartolt'))
    op.add_column('ont_inventory', sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('ont_inventory', sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_ont_inventory_olt_id', 'ont_inventory', ['olt_id'])


def downgrade() -> None:
    op.drop_index('ix_ont_inventory_olt_id', table_name='ont_inventory')
    op.drop_column('ont_inventory', 'last_seen_at')
    op.drop_column('ont_inventory', 'first_seen_at')
    op.drop_column('ont_inventory', 'source')
    op.drop_column('ont_inventory', 'onu_state')
    op.drop_column('ont_inventory', 'tx_power_dbm')
    op.drop_column('ont_inventory', 'rx_power_dbm')
    op.drop_column('ont_inventory', 'onu_id')
    op.drop_column('ont_inventory', 'port')
    op.drop_column('ont_inventory', 'slot')
    op.drop_column('ont_inventory', 'frame')
    op.drop_column('ont_inventory', 'olt_id')
