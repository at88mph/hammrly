from __future__ import annotations

from typing import Any, Optional

from hammrly_orchestrator.config import Settings
from hammrly_orchestrator.projects import safe_kueue_segment


def _workload_class(settings: Settings, kind: str) -> str:
    k = str(kind).strip().lower()
    if k == "headless":
        return "batch"
    return "interactive"


def cluster_queue_name_for_envelope(settings: Settings, envelope: dict[str, Any]) -> str:
    """Backing ClusterQueue name for quota (user CQ vs team project CQ)."""
    tenant = safe_kueue_segment(str(envelope["tenant_id"]))
    project_id = str(envelope.get("project_id") or "").strip()
    user_id = str(envelope.get("user_id") or "").strip()
    flags = envelope.get("_project_flags") or {}
    if isinstance(flags, dict) and flags.get("personal"):
        user_seg = safe_kueue_segment(user_id)
        return f"cq-{tenant}-u-{user_seg}"[:253]
    if project_id:
        proj = safe_kueue_segment(project_id)
        if isinstance(flags, dict) and flags.get("contributed_hardware"):
            return f"cq-{tenant}-p-{proj}-contrib"[:253]
        return f"cq-{tenant}-p-{proj}"[:253]
    user_seg = safe_kueue_segment(user_id)
    return f"cq-{tenant}-u-{user_seg}"[:253]


def resolve_kueue_local_queue(settings: Settings, envelope: dict[str, Any]) -> str:
    """
    LocalQueue name for kueue.x-k8s.io/queue-name.

    When HAMMRLY_KUEUE_ROUTING_MODE=legacy, falls back to per-kind env overrides only.
    """
    mode = settings.kueue_routing_mode.strip().lower()
    if mode == "legacy":
        return settings.kueue_local_queue_for_workload_kind(
            str(envelope.get("workload", {}).get("kind") or "")
        )

    tenant = safe_kueue_segment(str(envelope["tenant_id"]))
    workload = envelope.get("workload") or {}
    kind = str(workload.get("kind") or "headless")
    wclass = _workload_class(settings, kind)
    project_id = str(envelope.get("project_id") or "").strip()
    flags = envelope.get("_project_flags") or {}
    personal = isinstance(flags, dict) and bool(flags.get("personal"))

    if personal or not project_id:
        user_seg = safe_kueue_segment(str(envelope.get("user_id") or ""))
        return f"lq-{tenant}-u-{user_seg}-{wclass}"[:253]
    proj = safe_kueue_segment(project_id)
    return f"lq-{tenant}-p-{proj}-{wclass}"[:253]


def resolve_submit_namespace(settings: Settings, envelope: dict[str, Any]) -> str:
    """Kubernetes namespace for Job create (shared or per-user when enabled)."""
    if not settings.k8s_dedicated_namespace_per_user:
        return settings.k8s_namespace
    user_seg = safe_kueue_segment(str(envelope.get("user_id") or ""))
    tenant = safe_kueue_segment(str(envelope["tenant_id"]), max_len=20)
    return f"hammrly-{tenant}-u-{user_seg}"[:63]