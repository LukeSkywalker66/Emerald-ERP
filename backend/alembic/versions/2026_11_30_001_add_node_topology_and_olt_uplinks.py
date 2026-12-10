"""add node topology (vlans/arp) and olt_uplinks

Revision ID: 2026_11_30_001
Revises: 2026_11_13_001
Create Date: 2026-11-30 00:00:00.000000

1) Extiende `router_nodes` con la topología L2/L3 descubierta del Mikrotik:
   - `vlans`: /interface vlan (name, interface, vlan_id, comment)
   - `arp`:   /ip arp (address, mac_address, interface, comment)
2) Crea `olt_uplinks`: relación many-to-many OLT ↔ (nodo, vlan, rol) para
   deducir automáticamente el camino PPPoE → router → OLT.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = '2026_11_30_001'
down_revision: Union[str, Sequence[str], None] = '2026_11_13_001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('router_nodes', sa.Column('vlans', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('router_nodes', sa.Column('arp', postgresql.JSONB(astext_type=sa.Text()), nullable=True))

    op.create_table(
        'olt_uplinks',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('olt_id', sa.Integer(), sa.ForeignKey('olts.id', ondelete='CASCADE'), nullable=False),
        sa.Column('node_id', sa.Integer(), sa.ForeignKey('nodes.node_id', ondelete='CASCADE'), nullable=True),
        sa.Column('vlan', sa.Integer(), nullable=True),
        sa.Column('role', sa.String(20), nullable=False, server_default='uplink'),
        sa.Column('source', sa.String(20), nullable=False, server_default='auto'),
        sa.Column('confidence', sa.String(20), nullable=True, server_default='high'),
        sa.Column('evidence', sa.Text(), nullable=True),
        sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('olt_id', 'node_id', 'vlan', 'role', name='uq_olt_uplink_node_vlan_role'),
    )
    op.create_index('ix_olt_uplinks_olt_id', 'olt_uplinks', ['olt_id'])
    op.create_index('ix_olt_uplinks_node_id', 'olt_uplinks', ['node_id'])
    op.create_index('ix_olt_uplinks_vlan', 'olt_uplinks', ['vlan'])


def downgrade() -> None:
    op.drop_index('ix_olt_uplinks_vlan', table_name='olt_uplinks')
    op.drop_index('ix_olt_uplinks_node_id', table_name='olt_uplinks')
    op.drop_index('ix_olt_uplinks_olt_id', table_name='olt_uplinks')
    op.drop_table('olt_uplinks')

    op.drop_column('router_nodes', 'arp')
    op.drop_column('router_nodes', 'vlans')
