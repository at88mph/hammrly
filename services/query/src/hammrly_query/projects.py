from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from hammrly_query.jwt_auth import Principal
from hammrly_query.models import Project


def list_projects(session: Session, principal: Principal, *, team_only: bool = False) -> list[Project]:
    stmt = select(Project).order_by(Project.name)
    if principal.tenant_from_token:
        stmt = stmt.where(Project.tenant_id == principal.tenant_from_token)
    rows = list(session.scalars(stmt))
    if team_only:
        rows = [r for r in rows if not (r.flags or {}).get("personal")]
    return rows


def get_project(
    session: Session,
    principal: Principal,
    project_id: str,
) -> Optional[Project]:
    row = session.get(Project, project_id)
    if row is None:
        return None
    if principal.tenant_from_token and row.tenant_id != principal.tenant_from_token:
        return None
    return row