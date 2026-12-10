"""canonicalize olt_uplinks.node_id to router_nodes.id

Revision ID: 2026_11_30_002
Revises: 2026_11_30_001
Create Date: 2026-11-30 00:00:00.000000

`olt_uplinks.node_id` apuntaba al `nodes` legacy de ISPCube, pero el módulo
canónico de routers en Emerald es `router_nodes` (id). Los uplinks manuales se
capturan contra `router_nodes`, así que alineamos la FK a esa tabla.

Las filas existentes (todas `source='auto'` y experimentales) se descartan:
el job `discover_olt_topology` las regenera con el id canónico, y la captura
manual parte de cero.
"""
from typing import Sequence, Union

from alembic import op


revision: str = '2026_11_30_002'
down_revision: Union[str, Sequence[str], None] = '2026_11_30_001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Las filas actuales usan `nodes.node_id` (legacy). Como el id legacy no
    # corresponde 1:1 con `router_nodes.id`, y son solo filas auto experimentales,
    # se borran para evitar mapeos silenciosamente incorrectos.
    op.execute("DELETE FROM olt_uplinks")

    op.drop_constraint('olt_uplinks_node_id_fkey', 'olt_uplinks', type_='foreignkey')
    op.create_foreign_key(
        'olt_uplinks_node_id_fkey',
        'olt_uplinks',
        'router_nodes',
        ['node_id'],
        ['id'],
        ondelete='CASCADE',
    )


def downgrade() -> None:
    op.drop_constraint('olt_uplinks_node_id_fkey', 'olt_uplinks', type_='foreignkey')
    op.create_foreign_key(
        'olt_uplinks_node_id_fkey',
        'olt_uplinks',
        'nodes',
        ['node_id'],
        ['node_id'],
        ondelete='CASCADE',
    )
