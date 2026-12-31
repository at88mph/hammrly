from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from hammrly_orchestrator.persistence.models import Submission, UsageInterval

_TERMINAL = frozenset({"succeeded", "failed", "cancelled", "unknown", "dead_letter"})


def sync_usage_interval_on_status_change(
    session: Session,
    row: Submission,
    *,
    old_status: str,
    new_status: str,
    now: Optional[datetime] = None,
) -> None:
    if row.billing_cpu_millicores is None or row.billing_memory_bytes is None:
        return
    now = now or datetime.now(timezone.utc)
    gpu = int(row.gpu_count or 0)
    cpu = int(row.billing_cpu_millicores)
    mem = int(row.billing_memory_bytes)

    if new_status == "running" and old_status != "running":
        open_row = session.scalars(
            select(UsageInterval).where(
                UsageInterval.submission_id == row.submission_id,
                UsageInterval.ended_at.is_(None),
            )
        ).first()
        if open_row is None:
            session.add(
                UsageInterval(
                    submission_id=row.submission_id,
                    tenant_id=row.tenant_id,
                    user_id=row.user_id,
                    project_id=row.project_id,
                    campaign_id=row.campaign_id,
                    started_at=now,
                    cpu_millicores=cpu,
                    memory_bytes=mem,
                    gpu_count=gpu,
                    queue_name=row.queue_name,
                    cluster_id=row.cluster_id,
                )
            )

    if new_status in _TERMINAL and old_status == "running":
        open_row = session.scalars(
            select(UsageInterval).where(
                UsageInterval.submission_id == row.submission_id,
                UsageInterval.ended_at.is_(None),
            )
        ).first()
        if open_row is not None:
            open_row.ended_at = now