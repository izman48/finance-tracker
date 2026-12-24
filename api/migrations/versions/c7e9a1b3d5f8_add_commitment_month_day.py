"""The day of the month a commitment is set for, after a short month.

Additive: one nullable column, no backfill (null = the stored next date's own
day); the previous release ignores it.

Revision ID: c7e9a1b3d5f8
Revises: 3c6965e7da5d
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c7e9a1b3d5f8"
down_revision: Union[str, None] = "3c6965e7da5d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("commitment_rules", sa.Column("month_day", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("commitment_rules", "month_day")
