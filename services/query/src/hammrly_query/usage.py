from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hammrly_query.jwt_auth import Principal
from hammrly_query.models import UsageInterval


def aggregate_usage(
    session: Session,
    principal: Principal,
    *,
    from_ts: datetime,
    to_ts: datetime,
    user_id: Optional[str] = None,
    project_id: Optional[str] = None,
) -> dict[str, Any]:
    """Sum billable units for closed and open intervals overlapping [from_ts, to_ts]."""
    stmt = select(
        func.coalesce(func.sum(UsageInterval.cpu_millicores), 0),
        func.coalesce(func.sum(UsageInterval.memory_bytes), 0),
        func.coalesce(func.sum(UsageInterval.gpu_count), 0),
        func.count(UsageInterval.id),
    ).where(
        UsageInterval.started_at < to_ts,
        (UsageInterval.ended_at.is_(None)) | (UsageInterval.ended_at > from_ts),
    )
    if principal.tenant_from_token:
        stmt = stmt.where(UsageInterval.tenant_id == principal.tenant_from_token)
    if user_id:
        stmt = stmt.where(UsageInterval.user_id == user_id)
    if project_id:
        stmt = stmt.where(UsageInterval.project_id == project_id)

    row = session.execute(stmt).one()
    cpu_rows, mem_rows, gpu_rows, n = row
    # Approximate seconds: use interval length only for closed rows; open rows omitted in v1 aggregate
    return {
        "interval_count": int(n),
        "cpu_millicores_sum": int(cpu_rows or 0),
        "memory_bytes_sum": int(mem_rows or 0),
        "gpu_count_sum": int(gpu_rows or 0),
        "from": from_ts.isoformat(),
        "to": to_ts.isoformat(),
    }