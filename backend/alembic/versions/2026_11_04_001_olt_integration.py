"""olt integration: ampliar olts + tablas de integración y perfiles SNMP

Revision ID: 2026_11_04_001
Revises: 2026_10_30_002
Create Date: 2026-11-04 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision: str = '2026_11_04_001'
down_revision: Union[str, Sequence[str], None] = '2026_10_30_002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── Ampliar tabla olts ──
    op.add_column('olts', sa.Column('access_method', sa.String(10), nullable=False, server_default='auto'))
    op.add_column('olts', sa.Column('telnet_port', sa.Integer(), nullable=False, server_default='23'))
    op.add_column('olts', sa.Column('telnet_username', sa.String(100), nullable=True))
    op.add_column('olts', sa.Column('telnet_password_enc', sa.Text(), nullable=True))
    op.add_column('olts', sa.Column('last_integrated_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('olts', sa.Column('integration_status', sa.String(20), nullable=True))

    # ── Integración: runs + steps ──
    op.create_table(
        'olt_integration_runs',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('olt_id', sa.Integer(), sa.ForeignKey('olts.id', ondelete='CASCADE'), nullable=False),
        sa.Column('status', sa.String(20), nullable=False, server_default='running'),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_by', sa.String(255), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_olt_integration_runs_olt_id', 'olt_integration_runs', ['olt_id'])

    op.create_table(
        'olt_integration_steps',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('run_id', sa.Integer(), sa.ForeignKey('olt_integration_runs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('status', sa.String(20), nullable=False, server_default='pending'),
        sa.Column('output', sa.Text(), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_olt_integration_steps_run_id', 'olt_integration_steps', ['run_id'])

    # ── Perfiles SNMP data-driven ──
    op.create_table(
        'olt_snmp_profiles',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('vendor', sa.String(50), nullable=False),
        sa.Column('model', sa.String(100), nullable=True),
        sa.Column('oids', JSONB(), nullable=True),
        sa.Column('source', sa.String(20), nullable=False, server_default='auto'),
        sa.Column('status', sa.String(20), nullable=False, server_default='unconfirmed'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('vendor', 'model', name='uq_olt_snmp_profile_vendor_model'),
    )
    op.create_index('ix_olt_snmp_profiles_vendor', 'olt_snmp_profiles', ['vendor'])


def downgrade() -> None:
    op.drop_index('ix_olt_snmp_profiles_vendor', table_name='olt_snmp_profiles')
    op.drop_table('olt_snmp_profiles')

    op.drop_index('ix_olt_integration_steps_run_id', table_name='olt_integration_steps')
    op.drop_table('olt_integration_steps')

    op.drop_index('ix_olt_integration_runs_olt_id', table_name='olt_integration_runs')
    op.drop_table('olt_integration_runs')

    op.drop_column('olts', 'integration_status')
    op.drop_column('olts', 'last_integrated_at')
    op.drop_column('olts', 'telnet_password_enc')
    op.drop_column('olts', 'telnet_username')
    op.drop_column('olts', 'telnet_port')
    op.drop_column('olts', 'access_method')
