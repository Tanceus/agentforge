"""identify each store_record call, so a retry cannot save it twice

Revision ID: 0002_record_call_key
Revises: 0001_initial
Create Date: 2026-12-24

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_record_call_key"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Old rows keep a null key. Nulls never conflict, so existing duplicates do not block the index.
    op.add_column("stored_records", sa.Column("call_key", sa.String(length=80), nullable=True))
    op.create_index("uq_records_task_call", "stored_records", ["task_id", "call_key"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_records_task_call", table_name="stored_records")
    op.drop_column("stored_records", "call_key")
