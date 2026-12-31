from __future__ import annotations

import hashlib
import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from hammrly_orchestrator.persistence.models import Project

_PERSONAL_NAME = "Personal workspace"


def personal_project_id(tenant_id: str, user_id: str) -> str:
    """Deterministic personal project id for (tenant, user), max 256 chars."""
    key = f"{tenant_id.strip()}\0{user_id.strip()}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return f"personal-{digest}"


def _is_personal(flags: Any) -> bool:
    if isinstance(flags, dict):
        return bool(flags.get("personal"))
    return False


def get_project(session: Session, project_id: str) -> Optional[Project]:
    return session.get(Project, project_id)


def validate_team_project(session: Session, *, tenant_id: str, project_id: str) -> Project:
    row = session.get(Project, project_id)
    if row is None:
        raise ValueError(f"unknown project_id: {project_id}")
    if row.tenant_id != tenant_id:
        raise ValueError("project_id does not belong to tenant")
    if _is_personal(row.flags):
        raise ValueError("cannot submit to a personal project id directly; omit project_id")
    return row


def ensure_personal_project(session: Session, *, tenant_id: str, user_id: str) -> Project:
    pid = personal_project_id(tenant_id, user_id)
    row = session.get(Project, pid)
    if row is not None:
        if row.tenant_id != tenant_id:
            raise ValueError("personal project tenant mismatch")
        return row
    row = Project(
        project_id=pid,
        tenant_id=tenant_id,
        name=_PERSONAL_NAME,
        flags={"personal": True},
    )
    session.add(row)
    session.flush()
    return row


def resolve_effective_project_id(
    session: Session,
    *,
    tenant_id: str,
    user_id: str,
    client_project_id: Optional[str],
) -> tuple[str, Optional[str]]:
    """
    Return (effective_project_id, client_requested_project_id).
    client_project_id is set only when the client sent a team project.
    """
    if client_project_id is not None and str(client_project_id).strip():
        cp = str(client_project_id).strip()
        validate_team_project(session, tenant_id=tenant_id, project_id=cp)
        return cp, cp
    personal = ensure_personal_project(session, tenant_id=tenant_id, user_id=user_id)
    return personal.project_id, None


_RFC1123_SEGMENT = re.compile(r"[^a-z0-9-]+")


def safe_kueue_segment(value: str, *, max_len: int = 40) -> str:
    """Lowercase RFC1123-ish segment for Kueue object name parts."""
    s = value.strip().lower()
    if len(s) > max_len:
        s = hashlib.sha256(s.encode("utf-8")).hexdigest()[:max_len]
    s = _RFC1123_SEGMENT.sub("-", s)
    s = s.strip("-")
    return (s or "x")[:max_len]