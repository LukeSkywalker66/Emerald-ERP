"""create router_nodes table

Revision ID: 2026_11_11_001
Revises: 2026_11_04_004
Create Date: 2026-11-11 00:00:00.000000

Tabla canónica de nodos de red (routers Mikrotik) para el módulo de Nodos MVP.
Tabla paralela a `nodes` (ISPCube): `ispcube_node_id` es un vínculo blando.
Las credenciales de la API RouterOS se guardan cifradas (Fernet).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision: str = '2026_11_11_001'
down_revision: Union[str, Sequence[str], None] = '2026_11_04_004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'router_nodes',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('ispcube_node_id', sa.Integer(), nullable=True),
        sa.Column('ispcube_name', sa.String(100), nullable=True),
        sa.Column('management_ip', sa.String(255), nullable=False),
        sa.Column('api_port', sa.Integer(), nullable=False, server_default='8728'),
        sa.Column('api_user', sa.String(100), nullable=True),
        sa.Column('api_password_enc', sa.Text(), nullable=True),
        sa.Column('router_pub', sa.String(255), nullable=True),
        sa.Column('identities', JSONB(), nullable=True),
        sa.Column('routeros_version', sa.String(50), nullable=True),
        sa.Column('pools', JSONB(), nullable=True),
        sa.Column('interfaces', JSONB(), nullable=True),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('last_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_check_ok', sa.Boolean(), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('last_sync_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_sync_ok', sa.Boolean(), nullable=True),
        sa.Column('last_sync_error', sa.Text(), nullable=True),
        sa.Column('credentials_updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('credentials_updated_by', sa.String(255), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('ix_router_nodes_name', 'router_nodes', ['name'], unique=True)
    op.create_index('ix_router_nodes_ispcube_node_id', 'router_nodes', ['ispcube_node_id'])
    op.create_index('ix_router_nodes_router_pub', 'router_nodes', ['router_pub'])


def downgrade() -> None:
    op.drop_index('ix_router_nodes_router_pub', table_name='router_nodes')
    op.drop_index('ix_router_nodes_ispcube_node_id', table_name='router_nodes')
    op.drop_index('ix_router_nodes_name', table_name='router_nodes')
    op.drop_table('router_nodes')
