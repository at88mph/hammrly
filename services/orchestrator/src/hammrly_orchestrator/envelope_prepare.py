from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from hammrly_orchestrator.projects import get_project, resolve_effective_project_id


def _client_project_from_envelope(envelope: dict[str, Any]) -> str | None:
    explicit = envelope.get("client_requested_project_id")
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    pid = envelope.get("project_id")
    if pid is not None and str(pid).strip():
        p = str(pid).strip()
        if p.startswith("personal-"):
            return None
        return p
    return None


def enrich_envelope_projects(session: Session, envelope: dict[str, Any]) -> None:
    """Set effective project_id, client_requested_project_id, and _project_flags on envelope."""
    client = _client_project_from_envelope(envelope)
    effective, client_stored = resolve_effective_project_id(
        session,
        tenant_id=str(envelope["tenant_id"]),
        user_id=str(envelope["user_id"]),
        client_project_id=client,
    )
    envelope["project_id"] = effective
    if client_stored:
        envelope["client_requested_project_id"] = client_stored
    else:
        envelope.pop("client_requested_project_id", None)
    row = get_project(session, effective)
    if row is not None:
        envelope["_project_flags"] = dict(row.flags) if row.flags else {}
    else:
        envelope["_project_flags"] = {}