"""mark the shared demo account, so its restrictions follow the account

Revision ID: 0003_demo_user
Revises: 0002_record_call_key
Create Date: 2026-12-24

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_demo_user"
down_revision: Union[str, None] = "0002_record_call_key"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("is_demo", sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    op.drop_column("users", "is_demo")
