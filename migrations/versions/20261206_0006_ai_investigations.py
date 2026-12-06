"""Add persistent AI investigations and validated citations tables."""

import sqlalchemy as sa
from alembic import op

revision = "20261206_0006"
down_revision = "20261206_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "investigations",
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
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False, server_default="auto"),
        sa.Column(
            "provider_used", sa.String(length=32), nullable=False, server_default="deterministic"
        ),
        sa.Column("model_name", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="completed"),
        sa.Column("steps_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("verified_facts_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("inferences_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("hypotheses_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("recommended_tests_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("limitations_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_investigations_repository_id", "investigations", ["repository_id"])
    op.create_index("ix_investigations_ingestion_id", "investigations", ["ingestion_id"])
    op.create_index(
        "ix_investigation_repo_created", "investigations", ["repository_id", "created_at"]
    )

    op.create_table(
        "investigation_citations",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "investigation_id",
            sa.String(length=36),
            sa.ForeignKey("investigations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("commit_hash", sa.String(length=64), nullable=False),
        sa.Column("path", sa.String(length=1024), nullable=False),
        sa.Column("symbol_id", sa.String(length=36), nullable=True),
        sa.Column("qualified_name", sa.String(length=512), nullable=True),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("excerpt", sa.Text(), nullable=False, server_default=""),
        sa.Column("is_valid", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.create_index(
        "ix_investigation_citations_investigation_id",
        "investigation_citations",
        ["investigation_id"],
    )


def downgrade() -> None:
    op.drop_table("investigation_citations")
    op.drop_table("investigations")
