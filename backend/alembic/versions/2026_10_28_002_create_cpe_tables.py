"""create CPE/OLT tables

Revision ID: 2026_10_28_002
Revises: 2026_10_28_001
Create Date: 2026-10-28 00:00:00.000000

Crea las tablas del módulo CPE/TR-069 y OLT:
- olt_provisioning_profiles (matriz OLT x ONT de comandos OMCI)
- ont_inventory (estado de normalización por ONT)
- cpe_devices (índice TR-069)
- cpe_parameter_profiles (mapa TR-181 por vendor/modelo)
- cpe_hosts / cpe_wifi_status / cpe_lan_ports (cache de recolección)
- cpe_operations (auditoría de operaciones)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision: str = '2026_10_28_002'
down_revision: Union[str, Sequence[str], None] = '2026_10_28_001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _timestamps():
    return [
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        'olt_provisioning_profiles',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('olt_vendor', sa.String(50), nullable=False),
        sa.Column('olt_model', sa.String(100), nullable=True),
        sa.Column('ont_vendor', sa.String(50), nullable=False),
        sa.Column('ont_model', sa.String(100), nullable=True),
        sa.Column('omci_template', JSONB(), nullable=True),
        sa.Column('tr069_supported', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('status', sa.String(20), nullable=False, server_default='draft'),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('tested_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tested_by', sa.String(255), nullable=True),
        sa.Column('evidence', sa.Text(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('olt_vendor', 'olt_model', 'ont_vendor', 'ont_model', 'version', name='uq_olt_profile_combo_version'),
    )
    op.create_index('ix_olt_provisioning_profiles_olt_vendor', 'olt_provisioning_profiles', ['olt_vendor'])
    op.create_index('ix_olt_provisioning_profiles_ont_vendor', 'olt_provisioning_profiles', ['ont_vendor'])
    op.create_index('ix_olt_provisioning_profiles_status', 'olt_provisioning_profiles', ['status'])

    op.create_table(
        'ont_inventory',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('connection_id', sa.Integer(), sa.ForeignKey('connections.connection_id', ondelete='SET NULL'), nullable=True),
        sa.Column('serial_number', sa.String(100), nullable=False),
        sa.Column('olt_vendor', sa.String(50), nullable=True),
        sa.Column('olt_model', sa.String(100), nullable=True),
        sa.Column('ont_vendor', sa.String(50), nullable=True),
        sa.Column('ont_model', sa.String(100), nullable=True),
        sa.Column('tr069_manageable', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('tr069_enabled', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('normalization_status', sa.String(30), nullable=False, server_default='pending'),
        sa.Column('last_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_check_ok', sa.Boolean(), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('serial_number', name='uq_ont_inventory_serial'),
    )
    op.create_index('ix_ont_inventory_connection_id', 'ont_inventory', ['connection_id'])
    op.create_index('ix_ont_inventory_serial_number', 'ont_inventory', ['serial_number'])
    op.create_index('ix_ont_inventory_normalization_status', 'ont_inventory', ['normalization_status'])

    op.create_table(
        'cpe_devices',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('serial_number', sa.String(100), nullable=False),
        sa.Column('device_id', sa.String(100), nullable=True),
        sa.Column('vendor', sa.String(50), nullable=True),
        sa.Column('model_name', sa.String(100), nullable=True),
        sa.Column('product_class', sa.String(100), nullable=True),
        sa.Column('software_version', sa.String(100), nullable=True),
        sa.Column('last_inform', sa.DateTime(timezone=True), nullable=True),
        sa.Column('online', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('connection_id', sa.Integer(), sa.ForeignKey('connections.connection_id', ondelete='SET NULL'), nullable=True),
        sa.Column('synced_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('serial_number'),
    )
    op.create_index('ix_cpe_devices_serial_number', 'cpe_devices', ['serial_number'])
    op.create_index('ix_cpe_devices_connection_id', 'cpe_devices', ['connection_id'])

    op.create_table(
        'cpe_parameter_profiles',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('vendor', sa.String(50), nullable=False),
        sa.Column('model_pattern', sa.String(100), nullable=True),
        sa.Column('params', JSONB(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_cpe_parameter_profiles_vendor', 'cpe_parameter_profiles', ['vendor'])

    op.create_table(
        'cpe_hosts',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('connection_id', sa.Integer(), nullable=True),
        sa.Column('serial_number', sa.String(100), nullable=True),
        sa.Column('mac', sa.String(32), nullable=False),
        sa.Column('ip', sa.String(45), nullable=True),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('band', sa.String(10), nullable=True),
        sa.Column('rssi', sa.Integer(), nullable=True),
        sa.Column('lease_time', sa.Integer(), nullable=True),
        sa.Column('rx_bytes', sa.Integer(), nullable=True),
        sa.Column('tx_bytes', sa.Integer(), nullable=True),
        sa.Column('last_seen', sa.DateTime(timezone=True), nullable=True),
        sa.Column('synced_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_cpe_hosts_connection_id', 'cpe_hosts', ['connection_id'])
    op.create_index('ix_cpe_hosts_mac', 'cpe_hosts', ['mac'])

    op.create_table(
        'cpe_wifi_status',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('connection_id', sa.Integer(), nullable=True),
        sa.Column('serial_number', sa.String(100), nullable=True),
        sa.Column('ssid_2g', sa.String(100), nullable=True),
        sa.Column('ssid_5g', sa.String(100), nullable=True),
        sa.Column('channel_2g', sa.Integer(), nullable=True),
        sa.Column('channel_5g', sa.Integer(), nullable=True),
        sa.Column('enabled_2g', sa.Boolean(), nullable=True),
        sa.Column('enabled_5g', sa.Boolean(), nullable=True),
        sa.Column('psk_masked', sa.String(50), nullable=True),
        sa.Column('synced_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_cpe_wifi_status_connection_id', 'cpe_wifi_status', ['connection_id'])

    op.create_table(
        'cpe_lan_ports',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('connection_id', sa.Integer(), nullable=True),
        sa.Column('serial_number', sa.String(100), nullable=True),
        sa.Column('port_index', sa.Integer(), nullable=False),
        sa.Column('admin_status', sa.String(20), nullable=True),
        sa.Column('link_status', sa.String(20), nullable=True),
        sa.Column('speed', sa.String(20), nullable=True),
        sa.Column('duplex', sa.String(20), nullable=True),
        sa.Column('synced_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_cpe_lan_ports_connection_id', 'cpe_lan_ports', ['connection_id'])

    op.create_table(
        'cpe_operations',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('connection_id', sa.Integer(), nullable=True),
        sa.Column('serial_number', sa.String(100), nullable=True),
        sa.Column('operation_type', sa.String(50), nullable=False),
        sa.Column('payload_before', JSONB(), nullable=True),
        sa.Column('payload_after', JSONB(), nullable=True),
        sa.Column('status', sa.String(20), nullable=False, server_default='PENDING'),
        sa.Column('genieacs_task_id', sa.String(100), nullable=True),
        sa.Column('ticket_id', sa.Integer(), nullable=True),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_cpe_operations_connection_id', 'cpe_operations', ['connection_id'])
    op.create_index('ix_cpe_operations_operation_type', 'cpe_operations', ['operation_type'])
    op.create_index('ix_cpe_operations_status', 'cpe_operations', ['status'])
    op.create_index('ix_cpe_operations_ticket_id', 'cpe_operations', ['ticket_id'])


def downgrade() -> None:
    for idx in [
        'ix_cpe_operations_ticket_id', 'ix_cpe_operations_status', 'ix_cpe_operations_operation_type', 'ix_cpe_operations_connection_id',
        'ix_cpe_lan_ports_connection_id',
        'ix_cpe_wifi_status_connection_id',
        'ix_cpe_hosts_mac', 'ix_cpe_hosts_connection_id',
        'ix_cpe_parameter_profiles_vendor',
        'ix_cpe_devices_connection_id', 'ix_cpe_devices_serial_number',
        'ix_ont_inventory_normalization_status', 'ix_ont_inventory_serial_number', 'ix_ont_inventory_connection_id',
        'ix_olt_provisioning_profiles_status', 'ix_olt_provisioning_profiles_ont_vendor', 'ix_olt_provisioning_profiles_olt_vendor',
    ]:
        op.drop_index(idx, table_name=None)

    for table in [
        'cpe_operations', 'cpe_lan_ports', 'cpe_wifi_status', 'cpe_hosts',
        'cpe_parameter_profiles', 'cpe_devices', 'ont_inventory', 'olt_provisioning_profiles',
    ]:
        op.drop_table(table)
