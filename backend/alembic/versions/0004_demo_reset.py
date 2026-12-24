"""remember when the demo account was last reset

Revision ID: 0004_demo_reset
Revises: 0003_demo_user
Create Date: 2026-12-24

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_demo_reset"
down_revision: Union[str, None] = "0003_demo_user"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("demo_reset_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "demo_reset_at")
