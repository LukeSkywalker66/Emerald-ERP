"""seed capabilities del módulo CPE/TV en roles canónicos

Revision ID: 2026_10_28_003
Revises: 2026_10_28_002
Create Date: 2026-10-28 00:00:00.000000

Agrega de forma idempotente las capabilities:
- cpe.read / cpe.write / cpe.credentials
- tv_accounts.manage
a los roles canónicos correspondientes. `admin` ya tiene ["*"] (wildcard).
"""
import json
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2026_10_28_003'
down_revision: Union[str, Sequence[str], None] = '2026_10_28_002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# capability → roles que deben tenerla (sin incluir admin, cubierto por wildcard)
_NEW_CAPS_BY_ROLE = {
    "operador": ["cpe.read", "cpe.write", "cpe.credentials", "tv_accounts.manage"],
    "tecnico_encargado": ["cpe.read", "cpe.write"],
    "tecnico": ["cpe.read"],
}


def upgrade() -> None:
    bind = op.get_bind()

    for role_name, caps in _NEW_CAPS_BY_ROLE.items():
        row = bind.execute(
            sa.text("SELECT capabilities FROM roles WHERE name = :name"),
            {"name": role_name},
        ).first()
        if row is None:
            continue

        current = row[0] if isinstance(row[0], list) else (json.loads(row[0]) if row[0] else [])
        merged = list(dict.fromkeys([*(current or []), *caps]))
        bind.execute(
            sa.text("UPDATE roles SET capabilities = CAST(:caps AS jsonb) WHERE name = :name"),
            {"caps": json.dumps(merged), "name": role_name},
        )


def downgrade() -> None:
    bind = op.get_bind()
    remove = {"cpe.read", "cpe.write", "cpe.credentials", "tv_accounts.manage"}

    for role_name in _NEW_CAPS_BY_ROLE:
        row = bind.execute(
            sa.text("SELECT capabilities FROM roles WHERE name = :name"),
            {"name": role_name},
        ).first()
        if row is None:
            continue

        current = row[0] if isinstance(row[0], list) else (json.loads(row[0]) if row[0] else [])
        merged = [c for c in (current or []) if c not in remove]
        bind.execute(
            sa.text("UPDATE roles SET capabilities = CAST(:caps AS jsonb) WHERE name = :name"),
            {"caps": json.dumps(merged), "name": role_name},
        )
