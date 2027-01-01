"""Helpers for live-stack integration tests."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

import httpx
import jwt

logger = logging.getLogger(__name__)

_RFC1123_SEGMENT = re.compile(r"[^a-z0-9-]+")


def safe_kueue_segment(value: str, *, max_len: int = 40) -> str:
    """Match orchestrator hammrly_orchestrator.projects.safe_kueue_segment."""
    s = value.strip().lower()
    if len(s) > max_len:
        s = hashlib.sha256(s.encode("utf-8")).hexdigest()[:max_len]
    s = _RFC1123_SEGMENT.sub("-", s)
    s = s.strip("-")
    return (s or "x")[:max_len]


def expected_accounting_local_queue(
    *,
    tenant_id: str,
    user_id: str,
    team_project_id: Optional[str],
    batch: bool = True,
) -> str:
    """LocalQueue name when HAMMRLY_KUEUE_ROUTING_MODE=accounting."""
    tenant = safe_kueue_segment(tenant_id)
    wclass = "batch" if batch else "interactive"
    if team_project_id:
        proj = safe_kueue_segment(team_project_id)
        return f"lq-{tenant}-p-{proj}-{wclass}"[:253]
    user = safe_kueue_segment(user_id)
    return f"lq-{tenant}-u-{user}-{wclass}"[:253]


def expected_accounting_cluster_queue(
    *,
    tenant_id: str,
    user_id: str,
    team_project_id: Optional[str],
    personal_project: bool,
) -> str:
    tenant = safe_kueue_segment(tenant_id)
    if team_project_id and not personal_project:
        proj = safe_kueue_segment(team_project_id)
        return f"cq-{tenant}-p-{proj}"[:253]
    user = safe_kueue_segment(user_id)
    return f"cq-{tenant}-u-{user}"[:253]


@dataclass(frozen=True)
class IntegrationSettings:
    gateway_url: str
    query_url: str
    jwt_secret: str
    tenant_id: str
    project_id: str
    notebook_image: str
    desktop_image: str | None
    headless_image: str
    integration_sub: str
    workload_namespace: str
    poll_timeout_sec: float
    tls_verify: bool
    verify_k8s_labels: bool
    jobset_api_group: str
    jobset_api_version: str
    jobset_plural: str


def integration_settings_from_env() -> IntegrationSettings:
    insecure = os.environ.get("HAMMRLY_INTEGRATION_INSECURE_TLS", "").strip() == "1"
    return IntegrationSettings(
        gateway_url=os.environ.get("HAMMRLY_GATEWAY_URL", "http://localhost:8080").rstrip("/"),
        query_url=os.environ.get("HAMMRLY_QUERY_URL", "http://localhost:8081").rstrip("/"),
        jwt_secret=os.environ.get(
            "HAMMRLY_JWT_DEV_HMAC_SECRET",
            "dev-hammrly-jwt-secret-min-32b!!",
        ),
        tenant_id=os.environ.get("HAMMRLY_INTEGRATION_TENANT", "demo-tenant"),
        project_id=os.environ.get("HAMMRLY_INTEGRATION_PROJECT", "integration-tests"),
        notebook_image=os.environ.get(
            "HAMMRLY_NOTEBOOK_IMAGE",
            "jupyter/minimal-notebook:latest",
        ),
        desktop_image=os.environ.get("HAMMRLY_DESKTOP_IMAGE", "").strip() or None,
        headless_image=os.environ.get("HAMMRLY_HEADLESS_IMAGE", "busybox:1.36"),
        integration_sub=os.environ.get("HAMMRLY_INTEGRATION_SUB", "integration-user"),
        workload_namespace=os.environ.get("HAMMRLY_INTEGRATION_WORKLOAD_NAMESPACE", "hammrly"),
        poll_timeout_sec=float(os.environ.get("HAMMRLY_INTEGRATION_TIMEOUT_SEC", "900")),
        tls_verify=not insecure,
        verify_k8s_labels=os.environ.get("HAMMRLY_INTEGRATION_K8S_VERIFY", "").strip() == "1",
        jobset_api_group=os.environ.get("HAMMRLY_JOBSET_API_GROUP", "jobset.x-k8s.io"),
        jobset_api_version=os.environ.get("HAMMRLY_JOBSET_API_VERSION", "v1alpha2"),
        jobset_plural=os.environ.get("HAMMRLY_JOBSET_PLURAL", "jobsets"),
    )

_TERMINAL_FAILURE_STATUSES = frozenset[str](
    {
        "failed",
        "unknown",
        "succeeded",
    }
)


def integration_token(
    settings: IntegrationSettings,
    *,
    scope: str = "hammrly:jobs:submit hammrly:jobs:read aarc",
    sub: str = "integration-user",
) -> str:
    claims: dict[str, Any] = {
        "sub": sub,
        "hammrly_tenant_id": settings.tenant_id,
        "scope": scope,
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256")


def notebook_workload(
    settings: IntegrationSettings,
    *,
    name: str | None = None,
) -> dict[str, Any]:
    session_name = name or f"integration-notebook-{uuid.uuid4().hex[:12]}"
    return {
        "kind": "notebook",
        "name": session_name,
        "image": settings.notebook_image,
        "resources": {
            "cpu": "2",
            "memory": "4Gi",
        },
        "kind_options": {
            "jupyter": {"port": 8888},
        },
    }


def desktop_workload(
    settings: IntegrationSettings,
    *,
    name: str | None = None,
) -> dict[str, Any]:
    if not settings.desktop_image:
        raise ValueError("HAMMRLY_DESKTOP_IMAGE is required for desktop integration tests")
    session_name = name or f"integration-desktop-{uuid.uuid4().hex[:12]}"
    return {
        "kind": "desktop",
        "name": session_name,
        "image": settings.desktop_image,
        "resources": {
            "cpu": "4",
            "memory": "8Gi",
        },
        "kind_options": {
            "novnc": {"port": 6080},
        },
    }


def submit_desktop_session(
    client: httpx.Client,
    settings: IntegrationSettings,
    token: str,
    *,
    project_id: Optional[str] = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "workload": desktop_workload(settings),
    }
    if project_id is not None:
        body["project_id"] = project_id
    r = client.post(
        f"{settings.gateway_url}/v2/session",
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 202, r.text
    data = r.json()
    assert data.get("status") == "PENDING"
    assert "job_id" in data and "submission_id" in data
    return data


def submit_notebook_session(
    client: httpx.Client,
    settings: IntegrationSettings,
    token: str,
    *,
    project_id: Optional[str] = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "workload": notebook_workload(settings),
    }
    if project_id is not None:
        body["project_id"] = project_id
    r = client.post(
        f"{settings.gateway_url}/v2/session",
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 202, r.text
    data = r.json()
    assert data.get("status") == "PENDING"
    assert "job_id" in data and "submission_id" in data
    return data


def poll_job_until_ready(
    client: httpx.Client,
    settings: IntegrationSettings,
    job_id: str,
    token: str,
) -> dict[str, Any]:
    """Poll Query until status is ready or a terminal failure is observed."""
    delay = 1.0
    deadline = time.monotonic() + settings.poll_timeout_sec
    last: dict[str, Any] | None = None

    while time.monotonic() < deadline:
        r = client.get(
            f"{settings.query_url}/v1/jobs/{job_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        if r.status_code == 404:
            time.sleep(delay)
            delay = min(delay * 1.5, 5.0)
            continue
        assert r.status_code == 200, r.text
        last = r.json()
        status = last.get("status")
        logger.info("poll_job_until_ready: status: %s", status)
        if status == "ready":
            return last
        if status in _TERMINAL_FAILURE_STATUSES:
            raise AssertionError(
                f"job {job_id} reached terminal status {status!r} before ready: {last!r}"
            )
        time.sleep(delay)
        delay = min(delay * 1.5, 5.0)

    raise TimeoutError(
        f"job {job_id} did not reach status 'ready' within {settings.poll_timeout_sec}s; "
        f"last response: {last!r}"
    )


def assert_access_url_reachable(client: httpx.Client, access_url: str) -> None:
    """GET the session access URL and require a successful HTTP response."""
    assert access_url and access_url.strip(), "access_url must be set when status is ready"
    r = client.get(access_url)
    assert r.is_success, (
        f"access_url {access_url!r} returned {r.status_code}; body prefix: {r.text[:500]!r}"
    )


def headless_campaign_body(
    settings: IntegrationSettings,
    *,
    project_id: Optional[str] = None,
    item_key: str = "run-1",
) -> dict[str, Any]:
    """Minimal single-item headless campaign (no input_uri; workload exits 0)."""
    body: dict[str, Any] = {
        "campaign": {
            "name": f"phase1-{uuid.uuid4().hex[:8]}",
            "output_uri": "https://storage.example.invalid/out/{item_key}/",
        },
        "template": {
            "kind": "headless",
            "name": "phase1-headless",
            "image": settings.headless_image,
            "resources": {"cpu": "100m", "memory": "128Mi"},
            "kind_options": {
                "batch": {
                    "command": ["sh", "-c"],
                    "args": ["exit 0"],
                },
            },
        },
        "items": [{"item_key": item_key}],
    }
    if project_id is not None:
        body["project_id"] = project_id
    return body


def submit_headless_campaign(
    client: httpx.Client,
    settings: IntegrationSettings,
    token: str,
    *,
    project_id: Optional[str] = None,
) -> dict[str, Any]:
    body = headless_campaign_body(settings, project_id=project_id)
    r = client.post(
        f"{settings.gateway_url}/v2/campaigns",
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 202, r.text
    data = r.json()
    assert data.get("status") == "accepted"
    assert data.get("campaign_id")
    return data


_HEADLESS_SUCCESS = frozenset({"succeeded"})
_HEADLESS_FAILURE = frozenset({"failed", "unknown", "dead_letter", "cancelled"})


def poll_campaign_first_job_id(
    client: httpx.Client,
    settings: IntegrationSettings,
    campaign_id: str,
    token: str,
) -> str:
    delay = 1.0
    deadline = time.monotonic() + settings.poll_timeout_sec
    while time.monotonic() < deadline:
        r = client.get(
            f"{settings.query_url}/v1/me/campaigns/{campaign_id}/jobs",
            params={"limit": 10, "offset": 0},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200, r.text
        items = r.json().get("items") or []
        if items:
            job_id = items[0].get("job_id")
            if job_id:
                return str(job_id)
        time.sleep(delay)
        delay = min(delay * 1.5, 5.0)
    raise TimeoutError(
        f"campaign {campaign_id} produced no jobs within {settings.poll_timeout_sec}s"
    )


def fetch_job_detail(
    client: httpx.Client,
    settings: IntegrationSettings,
    job_id: str,
    token: str,
) -> dict[str, Any]:
    r = client.get(
        f"{settings.query_url}/v1/jobs/{job_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    return r.json()


def poll_job_until_succeeded(
    client: httpx.Client,
    settings: IntegrationSettings,
    job_id: str,
    token: str,
) -> dict[str, Any]:
    delay = 2.0
    deadline = time.monotonic() + settings.poll_timeout_sec
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = fetch_job_detail(client, settings, job_id, token)
        status = last.get("status")
        logger.info("poll_job_until_succeeded: job_id=%s status=%s", job_id, status)
        if status in _HEADLESS_SUCCESS:
            return last
        if status in _HEADLESS_FAILURE:
            raise AssertionError(
                f"job {job_id} failed with status {status!r}: {last!r}"
            )
        time.sleep(delay)
        delay = min(delay * 1.5, 10.0)
    raise TimeoutError(
        f"job {job_id} did not reach succeeded within {settings.poll_timeout_sec}s; last={last!r}"
    )


def assert_phase1_routing_on_job(
    detail: dict[str, Any],
    settings: IntegrationSettings,
    *,
    team_project_id: Optional[str],
    user_sub: str,
) -> None:
    """Assert Query fields match accounting-mode LocalQueue / ClusterQueue naming."""
    personal = not team_project_id
    expected_lq = expected_accounting_local_queue(
        tenant_id=settings.tenant_id,
        user_id=user_sub,
        team_project_id=team_project_id,
        batch=True,
    )
    expected_cq = expected_accounting_cluster_queue(
        tenant_id=settings.tenant_id,
        user_id=user_sub,
        team_project_id=team_project_id,
        personal_project=personal,
    )
    assert detail.get("queue_name") == expected_lq, (
        f"queue_name mismatch: got {detail.get('queue_name')!r}, want {expected_lq!r} "
        "(is HAMMRLY_KUEUE_ROUTING_MODE=accounting on orchestrator?)"
    )
    cq = detail.get("cluster_queue_name")
    assert cq == expected_cq, (
        f"cluster_queue_name mismatch: got {cq!r}, want {expected_cq!r}"
    )
    pid = detail.get("project_id")
    assert pid, "expected project_id on submission"
    if team_project_id:
        assert pid == team_project_id
    else:
        assert str(pid).startswith("personal-"), f"expected personal project_id, got {pid!r}"
    assert detail.get("tenant_id") == settings.tenant_id
    summary = detail.get("payload_summary") or {}
    assert summary.get("kind") == "headless"


def verify_jobset_kueue_labels(
    settings: IntegrationSettings,
    *,
    campaign_id: str,
    expected_local_queue: str,
    expected_project_id: str,
) -> None:
    """Optional: read JobSet metadata labels via in-cluster or local kubeconfig."""
    try:
        from kubernetes import client, config
        from kubernetes.client import ApiException
    except ImportError as e:
        raise RuntimeError(
            "pip install kubernetes>=28 or gateway dev extra with kubernetes for K8s verify"
        ) from e

    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()

    api = client.CustomObjectsApi()
    ns = settings.workload_namespace
    label = f"hammrly.io/campaign-id={campaign_id}"
    try:
        resp = api.list_namespaced_custom_object(
            group=settings.jobset_api_group,
            version=settings.jobset_api_version,
            namespace=ns,
            plural=settings.jobset_plural,
            label_selector=label,
        )
    except ApiException as e:
        raise AssertionError(
            f"list JobSets ns={ns} selector={label}: HTTP {e.status} {e.reason}"
        ) from e

    items = resp.get("items") or []
    assert items, f"no JobSet with {label} in namespace {ns!r}"
    meta = items[0].get("metadata") or {}
    labels = meta.get("labels") or {}
    assert labels.get("kueue.x-k8s.io/queue-name") == expected_local_queue, labels
    assert labels.get("hammrly.io/project-id"), labels
    assert labels.get("hammrly.io/tenant-id") == settings.tenant_id, labels
