"""Add CODEOWNERS rules and engineering intelligence snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "20261206_0007"
down_revision = "20261206_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "code_ownership_rules",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("pattern", sa.String(length=255), nullable=False),
        sa.Column("owners_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column(
            "source_path",
            sa.String(length=255),
            nullable=False,
            server_default=".github/CODEOWNERS",
        ),
        sa.Column("line_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_code_ownership_rules_repository_id", "code_ownership_rules", ["repository_id"]
    )

    op.create_table(
        "engineering_snapshots",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ingestion_id",
            sa.String(length=36),
            sa.ForeignKey("ingestions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("commit_hash", sa.String(length=64), nullable=False),
        sa.Column("hotspots_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("tech_debt_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("ownership_gaps_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("architecture_drift_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("contract_changes_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("summary_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_engineering_snapshots_repository_id", "engineering_snapshots", ["repository_id"]
    )
    op.create_index(
        "ix_engineering_snapshots_ingestion_id", "engineering_snapshots", ["ingestion_id"]
    )
    op.create_index(
        "ix_eng_snapshot_repo_created",
        "engineering_snapshots",
        ["repository_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("engineering_snapshots")
    op.drop_table("code_ownership_rules")
