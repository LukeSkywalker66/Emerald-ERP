"""create pppoe_resolutions

Revision ID: 2026_12_01_001
Revises: 2026_11_30_002
Create Date: 2026-12-01 00:00:00.000000

Tabla canónica PARALELA de resolución de conexiones por identidad PPPoE
(fuente Mikrotik). No altera `connections`, `subscribers`, `ont_inventory`
ni `ppp_secrets`: es un materializado nocturno para consultas ágiles de día.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = '2026_12_01_001'
down_revision: Union[str, Sequence[str], None] = '2026_11_30_002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'pppoe_resolutions',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('pppoe_username', sa.String(100), nullable=False),
        sa.Column('router_ip', sa.String(64), nullable=False),
        sa.Column('router_node_id', sa.Integer(), sa.ForeignKey('router_nodes.id', ondelete='SET NULL'), nullable=True),
        sa.Column('mac_address', sa.String(17), nullable=True),
        sa.Column('olt_id', sa.Integer(), sa.ForeignKey('olts.id', ondelete='SET NULL'), nullable=True),
        sa.Column('vlan', sa.Integer(), nullable=True),
        sa.Column('serial_number', sa.String(100), nullable=True),
        sa.Column('ont_location', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('ont_model', sa.String(100), nullable=True),
        sa.Column('connection_id', sa.Integer(), sa.ForeignKey('connections.connection_id', ondelete='SET NULL'), nullable=True),
        sa.Column('in_ispcube', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('tr069_enabled', sa.Boolean(), nullable=True),
        sa.Column('resolution_source', sa.String(30), nullable=True),
        sa.Column('resolution_error', sa.Text(), nullable=True),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('pppoe_username', 'router_ip', name='uq_pppoe_resolution_pppoe_router'),
    )
    op.create_index('ix_pppoe_resolutions_pppoe_username', 'pppoe_resolutions', ['pppoe_username'])
    op.create_index('ix_pppoe_resolutions_router_ip', 'pppoe_resolutions', ['router_ip'])
    op.create_index('ix_pppoe_resolutions_router_node_id', 'pppoe_resolutions', ['router_node_id'])
    op.create_index('ix_pppoe_resolutions_olt_id', 'pppoe_resolutions', ['olt_id'])
    op.create_index('ix_pppoe_resolutions_serial_number', 'pppoe_resolutions', ['serial_number'])


def downgrade() -> None:
    op.drop_table('pppoe_resolutions')
