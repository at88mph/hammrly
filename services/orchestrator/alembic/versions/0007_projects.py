"""Projects table and client-requested project id on submissions."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007_projects"
down_revision = "0006_campaign_jobset"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("project_id", sa.String(length=256), primary_key=True),
        sa.Column("tenant_id", sa.String(length=256), nullable=False),
        sa.Column("name", sa.String(length=253), nullable=False),
        sa.Column("flags", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_projects_tenant_id", "projects", ["tenant_id"])

    op.add_column(
        "submissions",
        sa.Column("client_requested_project_id", sa.String(length=256), nullable=True),
    )
    op.add_column(
        "campaigns",
        sa.Column("client_requested_project_id", sa.String(length=256), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("campaigns", "client_requested_project_id")
    op.drop_column("submissions", "client_requested_project_id")
    op.drop_index("ix_projects_tenant_id", table_name="projects")
    op.drop_table("projects")