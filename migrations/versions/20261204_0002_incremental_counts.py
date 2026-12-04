"""Track incremental ingestion work.

Revision ID: 20261204_0002
Revises: 20261202_0001
Create Date: 2026-12-04
"""

import sqlalchemy as sa
from alembic import op

revision = "20261204_0002"
down_revision = "20261202_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in ("files_reused", "files_changed", "files_deleted"):
        op.add_column(
            "ingestions",
            sa.Column(column, sa.Integer(), server_default="0", nullable=False),
        )


def downgrade() -> None:
    for column in ("files_deleted", "files_changed", "files_reused"):
        op.drop_column("ingestions", column)
