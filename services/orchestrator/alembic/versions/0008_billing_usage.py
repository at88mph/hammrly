"""Billing resource snapshots and usage intervals."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_billing_usage"
down_revision = "0007_projects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "submissions",
        sa.Column("billing_cpu_millicores", sa.Integer(), nullable=True),
    )
    op.add_column(
        "submissions",
        sa.Column("billing_memory_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "submissions",
        sa.Column("cluster_queue_name", sa.String(length=253), nullable=True),
    )

    op.create_table(
        "usage_intervals",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("submission_id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=256), nullable=False),
        sa.Column("user_id", sa.String(length=512), nullable=False),
        sa.Column("project_id", sa.String(length=256), nullable=True),
        sa.Column("campaign_id", sa.String(length=36), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cpu_millicores", sa.Integer(), nullable=False),
        sa.Column("memory_bytes", sa.BigInteger(), nullable=False),
        sa.Column("gpu_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("queue_name", sa.String(length=256), nullable=True),
        sa.Column("cluster_id", sa.String(length=128), nullable=True),
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["submissions.submission_id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_usage_intervals_submission_id", "usage_intervals", ["submission_id"])
    op.create_index("ix_usage_intervals_tenant_started", "usage_intervals", ["tenant_id", "started_at"])
    op.create_index("ix_usage_intervals_user_started", "usage_intervals", ["user_id", "started_at"])
    op.create_index("ix_usage_intervals_project_started", "usage_intervals", ["project_id", "started_at"])


def downgrade() -> None:
    op.drop_index("ix_usage_intervals_project_started", table_name="usage_intervals")
    op.drop_index("ix_usage_intervals_user_started", table_name="usage_intervals")
    op.drop_index("ix_usage_intervals_tenant_started", table_name="usage_intervals")
    op.drop_index("ix_usage_intervals_submission_id", table_name="usage_intervals")
    op.drop_table("usage_intervals")
    op.drop_column("submissions", "cluster_queue_name")
    op.drop_column("submissions", "billing_memory_bytes")
    op.drop_column("submissions", "billing_cpu_millicores")