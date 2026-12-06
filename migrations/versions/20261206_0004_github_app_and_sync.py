"""Add GitHub App installations, webhook deliveries, and synced repo entities."""

import sqlalchemy as sa
from alembic import op

revision = "20261206_0004"
down_revision = "20261206_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "github_installations",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "organization_id",
            sa.String(length=36),
            sa.ForeignKey("organizations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("installation_id", sa.Integer(), nullable=False, unique=True),
        sa.Column("account_login", sa.String(length=255), nullable=False),
        sa.Column(
            "account_type", sa.String(length=32), nullable=False, server_default="Organization"
        ),
        sa.Column(
            "target_type", sa.String(length=32), nullable=False, server_default="Organization"
        ),
        sa.Column(
            "repository_selection", sa.String(length=32), nullable=False, server_default="all"
        ),
        sa.Column("permissions_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_github_installations_organization_id", "github_installations", ["organization_id"]
    )
    op.create_index(
        "ix_github_installations_installation_id", "github_installations", ["installation_id"]
    )

    with op.batch_alter_table("repositories") as batch_op:
        batch_op.add_column(
            sa.Column("github_installation_id", sa.String(length=36), nullable=True)
        )
        batch_op.add_column(sa.Column("github_repo_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("github_full_name", sa.String(length=255), nullable=True))
        batch_op.create_foreign_key(
            "fk_repositories_github_installation",
            "github_installations",
            ["github_installation_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            "ix_repositories_github_installation_id", ["github_installation_id"]
        )
        batch_op.create_index("ix_repositories_github_repo_id", ["github_repo_id"])
        batch_op.create_index("ix_repositories_github_full_name", ["github_full_name"])

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("delivery_id", sa.String(length=128), nullable=False, unique=True),
        sa.Column("event_name", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=True),
        sa.Column("installation_id", sa.Integer(), nullable=True),
        sa.Column("repository_full_name", sa.String(length=255), nullable=True),
        sa.Column(
            "signature_valid", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="accepted"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_webhook_deliveries_delivery_id", "webhook_deliveries", ["delivery_id"])
    op.create_index("ix_webhook_deliveries_event_name", "webhook_deliveries", ["event_name"])
    op.create_index(
        "ix_webhook_deliveries_installation_id", "webhook_deliveries", ["installation_id"]
    )
    op.create_index(
        "ix_webhook_deliveries_repo_full_name", "webhook_deliveries", ["repository_full_name"]
    )
    op.create_index("ix_webhook_received_at", "webhook_deliveries", ["received_at"])

    op.create_table(
        "github_branches",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("head_sha", sa.String(length=64), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("protected", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("repository_id", "name", name="uq_gh_branch_repo_name"),
    )
    op.create_index("ix_github_branches_repository_id", "github_branches", ["repository_id"])

    op.create_table(
        "github_commits",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sha", sa.String(length=64), nullable=False),
        sa.Column("author_name", sa.String(length=255), nullable=True),
        sa.Column("author_email", sa.String(length=255), nullable=True),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("repository_id", "sha", name="uq_gh_commit_repo_sha"),
    )
    op.create_index("ix_github_commits_repository_id", "github_commits", ["repository_id"])

    op.create_table(
        "github_pull_requests",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("github_pr_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("state", sa.String(length=24), nullable=False, server_default="open"),
        sa.Column("draft", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("author_login", sa.String(length=255), nullable=True),
        sa.Column("base_ref", sa.String(length=255), nullable=False),
        sa.Column("base_sha", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("head_ref", sa.String(length=255), nullable=False),
        sa.Column("head_sha", sa.String(length=64), nullable=False),
        sa.Column("merge_commit_sha", sa.String(length=64), nullable=True),
        sa.Column("html_url", sa.String(length=512), nullable=True),
        sa.Column("changed_files_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("additions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deletions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("repository_id", "number", name="uq_gh_pr_repo_number"),
    )
    op.create_index(
        "ix_github_pull_requests_repository_id", "github_pull_requests", ["repository_id"]
    )

    op.create_table(
        "github_issues",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("github_issue_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("state", sa.String(length=24), nullable=False, server_default="open"),
        sa.Column("author_login", sa.String(length=255), nullable=True),
        sa.Column("labels_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("html_url", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("repository_id", "number", name="uq_gh_issue_repo_number"),
    )
    op.create_index("ix_github_issues_repository_id", "github_issues", ["repository_id"])

    op.create_table(
        "github_releases",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(length=36),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("github_release_id", sa.Integer(), nullable=True),
        sa.Column("tag_name", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=512), nullable=True),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("target_commitish", sa.String(length=255), nullable=True),
        sa.Column("draft", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("prerelease", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("html_url", sa.String(length=512), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("repository_id", "tag_name", name="uq_gh_release_repo_tag"),
    )
    op.create_index("ix_github_releases_repository_id", "github_releases", ["repository_id"])


def downgrade() -> None:
    op.drop_table("github_releases")
    op.drop_table("github_issues")
    op.drop_table("github_pull_requests")
    op.drop_table("github_commits")
    op.drop_table("github_branches")
    op.drop_table("webhook_deliveries")
    with op.batch_alter_table("repositories") as batch_op:
        batch_op.drop_index("ix_repositories_github_full_name")
        batch_op.drop_index("ix_repositories_github_repo_id")
        batch_op.drop_index("ix_repositories_github_installation_id")
        batch_op.drop_constraint("fk_repositories_github_installation", type_="foreignkey")
        batch_op.drop_column("github_full_name")
        batch_op.drop_column("github_repo_id")
        batch_op.drop_column("github_installation_id")
    op.drop_table("github_installations")
