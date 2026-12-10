"""create olts table

Revision ID: 2026_10_30_001
Revises: 2026_10_28_003
Create Date: 2026-10-30 00:00:00.000000

Tabla dinámica de OLTs (acceso directo SNMP/SSH). Los secretos se guardan
cifrados (Fernet) y nunca se exponen por la API.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2026_10_30_001'
down_revision: Union[str, Sequence[str], None] = '2026_10_28_003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'olts',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('vendor', sa.String(50), nullable=False, server_default='huawei'),
        sa.Column('model', sa.String(100), nullable=True),
        sa.Column('node_id', sa.Integer(), sa.ForeignKey('nodes.node_id', ondelete='SET NULL'), nullable=True),
        sa.Column('host', sa.String(255), nullable=False),
        sa.Column('ssh_port', sa.Integer(), nullable=False, server_default='22'),
        sa.Column('ssh_username', sa.String(100), nullable=True),
        sa.Column('ssh_password_enc', sa.Text(), nullable=True),
        sa.Column('snmp_version', sa.String(10), nullable=False, server_default='2c'),
        sa.Column('snmp_port', sa.Integer(), nullable=False, server_default='161'),
        sa.Column('snmp_community_enc', sa.Text(), nullable=True),
        sa.Column('omci_mode', sa.String(20), nullable=False, server_default='vendor'),
        sa.Column('data_vlan', sa.Integer(), nullable=True),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('last_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_check_ok', sa.Boolean(), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('credentials_updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('credentials_updated_by', sa.String(255), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('ix_olts_name', 'olts', ['name'], unique=True)
    op.create_index('ix_olts_vendor', 'olts', ['vendor'])
    op.create_index('ix_olts_node_id', 'olts', ['node_id'])


def downgrade() -> None:
    op.drop_index('ix_olts_node_id', table_name='olts')
    op.drop_index('ix_olts_vendor', table_name='olts')
    op.drop_index('ix_olts_name', table_name='olts')
    op.drop_table('olts')
