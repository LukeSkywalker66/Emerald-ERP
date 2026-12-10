"""add tv_account_id to tickets

Revision ID: 2026_10_28_001
Revises: 2026_10_16_002
Create Date: 2026-10-28 00:00:00.000000

Vincula el ticket de instalación TV con la cuenta de TV asignada.
La FK es nullable y con ondelete=SET NULL: si la cuenta se elimina,
el ticket conserva la referencia histórica como NULL.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2026_10_28_001'
down_revision: Union[str, Sequence[str], None] = '2026_10_16_002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'tickets',
        sa.Column(
            'tv_account_id',
            sa.Integer(),
            sa.ForeignKey('tv_accounts.id', name='fk_tickets_tv_account_id', ondelete='SET NULL'),
            nullable=True,
            comment='Cuenta de TV asignada por este ticket (tv_accounts.id)',
        ),
    )
    op.create_index('ix_tickets_tv_account_id', 'tickets', ['tv_account_id'])


def downgrade() -> None:
    op.drop_index('ix_tickets_tv_account_id', table_name='tickets')
    op.drop_constraint('fk_tickets_tv_account_id', 'tickets', type_='foreignkey')
    op.drop_column('tickets', 'tv_account_id')
