"""Add PR Intelligence analysis, architecture rules, and GitHub Check Runs."""

import sqlalchemy as sa
from alembic import op

revision = "20261206_0005"
down_revision = "20261206_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pr_analyses",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "pull_request_id",
            sa.String(length=36),
            sa.ForeignKey("github_pull_requests.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("base_commit", sa.String(length=64), nullable=False),
        sa.Column("head_commit", sa.String(length=64), nullable=False),
        sa.Column("base_ingestion_id", sa.String(length=36), nullable=True),
        sa.Column("head_ingestion_id", sa.String(length=36), nullable=True),
        sa.Column("risk_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("risk_level", sa.String(length=16), nullable=False, server_default="low"),
        sa.Column("risk_breakdown_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("modified_files_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("impacted_symbols_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("impacted_routes_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("recommended_tests_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("coverage_gaps_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column(
            "architecture_violations_json", sa.Text(), nullable=False, server_default="[]"
        ),
        sa.Column("summary_markdown", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_pr_analyses_repository_id", "pr_analyses", ["repository_id"])
    op.create_index("ix_pr_analyses_pull_request_id", "pr_analyses", ["pull_request_id"])
    op.create_index("ix_pr_analyses_pr_number", "pr_analyses", ["pr_number"])
    op.create_index(
        "ix_pr_analysis_repo_created", "pr_analyses", ["repository_id", "created_at"]
    )

    op.create_table(
        "architecture_rules",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("source_pattern", sa.String(length=255), nullable=False),
        sa.Column("forbidden_target_pattern", sa.String(length=255), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False, server_default="warning"),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_architecture_rules_repository_id", "architecture_rules", ["repository_id"])

    op.create_table(
        "github_check_runs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "pr_analysis_id",
            sa.String(length=36),
            sa.ForeignKey("pr_analyses.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("github_check_run_id", sa.Integer(), nullable=True),
        sa.Column(
            "name",
            sa.String(length=128),
            nullable=False,
            server_default="CodeMind PR Intelligence",
        ),
        sa.Column("head_sha", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="completed"),
        sa.Column("conclusion", sa.String(length=24), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("annotations_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("details_url", sa.String(length=512), nullable=True),
        sa.Column(
            "published_to_github", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_github_check_runs_repository_id", "github_check_runs", ["repository_id"])
    op.create_index("ix_github_check_runs_pr_analysis_id", "github_check_runs", ["pr_analysis_id"])
    op.create_index(
        "ix_gh_check_repo_sha", "github_check_runs", ["repository_id", "head_sha"]
    )


def downgrade() -> None:
    op.drop_table("github_check_runs")
    op.drop_table("architecture_rules")
    op.drop_table("pr_analyses")
