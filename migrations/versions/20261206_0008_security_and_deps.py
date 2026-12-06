"""Add dependency manifests and vulnerability reachability tables."""

import sqlalchemy as sa
from alembic import op

revision = "20261206_0008"
down_revision = "20261206_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dependency_manifest_items",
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
        sa.Column("ecosystem", sa.String(length=24), nullable=False),
        sa.Column("package_name", sa.String(length=255), nullable=False),
        sa.Column("version_spec", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("resolved_version", sa.String(length=64), nullable=True),
        sa.Column("manifest_path", sa.String(length=512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_dependency_manifest_items_repository_id",
        "dependency_manifest_items",
        ["repository_id"],
    )
    op.create_index(
        "ix_dependency_manifest_items_ingestion_id",
        "dependency_manifest_items",
        ["ingestion_id"],
    )
    op.create_index(
        "ix_dependency_manifest_items_package_name",
        "dependency_manifest_items",
        ["package_name"],
    )

    op.create_table(
        "dependency_vulnerabilities",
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
        sa.Column("advisory_id", sa.String(length=128), nullable=False),
        sa.Column("ecosystem", sa.String(length=24), nullable=False),
        sa.Column("package_name", sa.String(length=255), nullable=False),
        sa.Column("installed_version", sa.String(length=64), nullable=True),
        sa.Column("fixed_version", sa.String(length=64), nullable=True),
        sa.Column("severity", sa.String(length=16), nullable=False, server_default="medium"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("is_imported", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_called", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "reachability_status",
            sa.String(length=24),
            nullable=False,
            server_default="declared_only",
        ),
        sa.Column("reachability_paths_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_dependency_vulnerabilities_repository_id",
        "dependency_vulnerabilities",
        ["repository_id"],
    )
    op.create_index(
        "ix_dependency_vulnerabilities_ingestion_id",
        "dependency_vulnerabilities",
        ["ingestion_id"],
    )
    op.create_index(
        "ix_vuln_repo_created",
        "dependency_vulnerabilities",
        ["repository_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("dependency_vulnerabilities")
    op.drop_table("dependency_manifest_items")
