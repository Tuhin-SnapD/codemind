"""Add GitHub Actions workflows and CI/CD workflow runs tables."""

import sqlalchemy as sa
from alembic import op

revision = "20261206_0009"
down_revision = "20261206_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ci_workflows",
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
        sa.Column("path", sa.String(length=512), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("triggers_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("jobs_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ci_workflows_repository_id", "ci_workflows", ["repository_id"])
    op.create_index("ix_ci_workflows_ingestion_id", "ci_workflows", ["ingestion_id"])

    op.create_table(
        "ci_workflow_runs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("github_run_id", sa.Integer(), nullable=True),
        sa.Column("workflow_name", sa.String(length=255), nullable=False),
        sa.Column("workflow_path", sa.String(length=512), nullable=True),
        sa.Column("head_branch", sa.String(length=255), nullable=True),
        sa.Column("head_sha", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="completed"),
        sa.Column("conclusion", sa.String(length=24), nullable=True),
        sa.Column("failed_jobs_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("html_url", sa.String(length=512), nullable=True),
        sa.Column("run_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ci_workflow_runs_repository_id", "ci_workflow_runs", ["repository_id"])
    op.create_index("ix_ci_workflow_runs_github_run_id", "ci_workflow_runs", ["github_run_id"])
    op.create_index("ix_ci_workflow_runs_head_sha", "ci_workflow_runs", ["head_sha"])
    op.create_index(
        "ix_ci_runs_repo_created", "ci_workflow_runs", ["repository_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_table("ci_workflow_runs")
    op.drop_table("ci_workflows")
