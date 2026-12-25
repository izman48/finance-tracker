"""A card repayment the user skipped, e.g. because it was paid early.

Additive: one nullable column; the previous release ignores it (a skipped
payment shows again until the release is back).

Revision ID: b4d6f8a0c2e5
Revises: 3c6965e7da5d
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b4d6f8a0c2e5"
down_revision: Union[str, None] = "3c6965e7da5d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("account_settings", sa.Column("repayment_skipped_through", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("account_settings", "repayment_skipped_through")
