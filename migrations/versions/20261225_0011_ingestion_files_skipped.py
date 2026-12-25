"""Count source files skipped for size during ingestion."""

import sqlalchemy as sa
from alembic import op

revision = "20261225_0011"
down_revision = "20261213_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ingestions",
        sa.Column("files_skipped", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("ingestions", "files_skipped")
