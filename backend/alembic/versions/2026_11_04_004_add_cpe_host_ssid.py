"""add cpe_hosts.ssid (SSID al que está asociado cada host WiFi)

Revision ID: 2026_11_04_004
Revises: 2026_11_04_003
Create Date: 2026-11-04 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2026_11_04_004'
down_revision: Union[str, Sequence[str], None] = '2026_11_04_003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('cpe_hosts', sa.Column('ssid', sa.String(100), nullable=True))


def downgrade() -> None:
    op.drop_column('cpe_hosts', 'ssid')
