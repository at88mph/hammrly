from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hammrly_orchestrator.k8s.job_state import map_job_to_submission_status, watch_event_payload
from hammrly_orchestrator.k8s.labels import (
    LABEL_SUBMISSION_ID,
    normalize_job_id_label_value,
    normalize_user_id_label_value,
)
from hammrly_orchestrator.billing.resources import billing_snapshot_from_workload
from hammrly_orchestrator.k8s.pod_spec import effective_gpu_count
from hammrly_orchestrator.persistence.billing import sync_usage_interval_on_status_change
from hammrly_orchestrator.k8s.workload_error import compact_error_payload, status_detail_from_error
from hammrly_orchestrator.envelope_prepare import enrich_envelope_projects
from hammrly_orchestrator.persistence.models import (
    Campaign,
    Submission,
    SubmissionEvent,
    UserNotification,
)

logger = logging.getLogger(__name__)

TERMINAL_SUBMISSION_STATUSES = frozenset(
    {"succeeded", "failed", "unknown", "cancelled", "dead_letter"}
)
FAILURE_LIKE_STATUSES = frozenset({"failed", "unknown", "cancelled", "dead_letter"})


def _parse_requested_at(raw: Any) -> Optional[datetime]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    s = str(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


class SubmissionRepository:
    """Persistence for submissions and lifecycle events (orchestrator writer)."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    @contextmanager
    def _session(self) -> Any:
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @staticmethod
    def _touch(now: datetime, row: Submission) -> None:
        row.updated_at = now

    @staticmethod
    def _add_event(
        session: Session,
        submission_id: str,
        event_type: str,
        payload: Optional[dict[str, Any]] = None,
    ) -> None:
        session.add(
            SubmissionEvent(
                submission_id=submission_id,
                event_type=event_type,
                payload_json=payload,
            )
        )

    @staticmethod
    def _counts_get(counts: dict[str, Any], key: str) -> int:
        v = counts.get(key, 0)
        try:
            return int(v)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _counts_adjust(counts: dict[str, Any], key: str, delta: int) -> None:
        counts[key] = max(0, SubmissionRepository._counts_get(counts, key) + delta)

    def prepare_envelope(self, envelope: dict[str, Any]) -> None:
        """Resolve effective project_id and flags (personal vs team)."""
        with self._session() as session:
            enrich_envelope_projects(session, envelope)

    def record_project_rejected(
        self,
        envelope: dict[str, Any],
        *,
        redis_message_id: Optional[str],
        detail: str,
        cluster_id: str,
    ) -> None:
        """Persist a poison submission when project resolution fails."""
        now = datetime.now(timezone.utc)
        sid = envelope["submission_id"]
        workload = envelope.get("workload") or {}
        with self._session() as session:
            row = session.get(Submission, sid)
            if row is None:
                row = Submission(
                    submission_id=sid,
                    job_id=str(envelope["job_id"]).strip(),
                    tenant_id=envelope["tenant_id"],
                    user_id=envelope["user_id"],
                    status="dead_letter",
                    status_detail=detail[:2000],
                    queue_name="n/a",
                    cluster_id=cluster_id,
                    redis_stream_message_id=redis_message_id,
                    priority=workload.get("priority"),
                    gpu_count=effective_gpu_count(workload) if isinstance(workload, dict) else 0,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.status = "dead_letter"
                row.status_detail = detail[:2000]
                self._touch(now, row)
            self._add_event(session, sid, "invalid_project", {"detail": detail})

    def record_received(
        self,
        envelope: dict[str, Any],
        *,
        queue_name: str,
        cluster_id: str,
        redis_message_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
        item_key: Optional[str] = None,
        completion_index: Optional[int] = None,
        cluster_queue_name: Optional[str] = None,
    ) -> None:
        workload = envelope["workload"]
        now = datetime.now(timezone.utc)
        project_id = envelope.get("project_id")
        if project_id is not None:
            project_id = str(project_id).strip() or None
        client_req = envelope.get("client_requested_project_id")
        if client_req is not None:
            client_req = str(client_req).strip() or None
        try:
            billing_cpu, billing_mem, _ = billing_snapshot_from_workload(workload)
        except ValueError:
            billing_cpu, billing_mem = None, None
        summary: dict[str, Any] = {
            "kind": workload.get("kind"),
            "name": workload.get("name"),
            "image": workload.get("image"),
            "gpu_count": effective_gpu_count(workload),
            "needs_ingress": bool(workload.get("needs_ingress")),
        }
        with self._session() as session:
            sid = envelope["submission_id"]
            row = session.get(Submission, sid)
            if row is None:
                row = Submission(
                    submission_id=sid,
                    job_id=str(envelope["job_id"]).strip(),
                    tenant_id=envelope["tenant_id"],
                    project_id=project_id,
                    client_requested_project_id=client_req,
                    user_id=envelope["user_id"],
                    status="received",
                    queue_name=queue_name,
                    priority=workload.get("priority"),
                    gpu_count=effective_gpu_count(workload),
                    cluster_id=cluster_id,
                    requested_at=_parse_requested_at(envelope.get("requested_at")),
                    redis_stream_message_id=redis_message_id,
                    payload_summary=summary,
                    campaign_id=campaign_id,
                    item_key=item_key,
                    completion_index=completion_index,
                    billing_cpu_millicores=billing_cpu,
                    billing_memory_bytes=billing_mem,
                    cluster_queue_name=cluster_queue_name,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                self._add_event(session, sid, "queued", {"redis_message_id": redis_message_id})
            else:
                row.redis_stream_message_id = redis_message_id or row.redis_stream_message_id
                row.gpu_count = effective_gpu_count(workload)
                if project_id:
                    row.project_id = project_id
                if client_req is not None:
                    row.client_requested_project_id = client_req
                if billing_cpu is not None:
                    row.billing_cpu_millicores = billing_cpu
                if billing_mem is not None:
                    row.billing_memory_bytes = billing_mem
                if cluster_queue_name:
                    row.cluster_queue_name = cluster_queue_name
                self._touch(now, row)
                self._add_event(session, sid, "redelivered", {"redis_message_id": redis_message_id})

    def mark_building_spec(self, submission_id: str) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Submission, submission_id)
            if row is None:
                logger.warning("mark_building_spec: unknown submission_id=%s", submission_id)
                return
            row.status = "building_spec"
            row.status_detail = None
            self._touch(now, row)
            self._add_event(session, submission_id, "building_spec", None)

    def mark_k8s_created(
        self,
        submission_id: str,
        *,
        job_name: str,
        namespace: str,
        job_uid: str,
        resource_version: Optional[str],
        queue_name: str,
    ) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Submission, submission_id)
            if row is None:
                logger.warning("mark_k8s_created: unknown submission_id=%s", submission_id)
                return
            row.status = "submitted_to_cluster"
            row.status_detail = None
            row.k8s_job_name = job_name
            row.k8s_namespace = namespace
            row.k8s_job_uid = job_uid
            row.k8s_resource_version = resource_version
            row.queue_name = queue_name
            self._touch(now, row)
            self._add_event(
                session,
                submission_id,
                "k8s_create_ok",
                {"job_name": job_name, "namespace": namespace, "uid": job_uid, "rv": resource_version},
            )

    def update_submission_access_url(self, submission_id: str, url: Optional[str]) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Submission, submission_id)
            if row is None:
                logger.warning("update_submission_access_url: unknown submission_id=%s", submission_id)
                return
            row.access_url = url
            self._touch(now, row)
            self._add_event(session, submission_id, "access_url_set", {"access_url": url})

    def apply_job_watch_update(
        self,
        job: Any,
        *,
        deleted: bool = False,
        label_job_id: Optional[str] = None,
        label_user_id: Optional[str] = None,
        workload_error: Optional[dict[str, Any]] = None,
    ) -> None:
        """Persist status from a Job watch event. `job` is V1Job."""
        from kubernetes.client import V1Job

        if not isinstance(job, V1Job):
            return
        meta = job.metadata
        if not meta or not meta.labels:
            return
        sid = meta.labels.get(LABEL_SUBMISSION_ID)
        if not sid:
            return
        rv = meta.resource_version
        now = datetime.now(timezone.utc)

        if deleted:
            new_status = "unknown"
            detail = "Job object deleted in cluster"
        else:
            new_status, detail = map_job_to_submission_status(job)

        err_payload: Optional[dict[str, Any]] = None
        if workload_error and new_status == "failed" and not deleted:
            err_payload = compact_error_payload(workload_error)
            detail = status_detail_from_error(workload_error)

        with self._session() as session:
            row = session.get(Submission, sid)
            if row is None:
                logger.debug("watch update for unknown submission_id=%s (skipped)", sid)
                return

            if label_job_id:
                expected_j = normalize_job_id_label_value(row.job_id)
                if label_job_id not in (expected_j, str(row.job_id).strip()):
                    logger.warning(
                        "job_id label mismatch submission_id=%s db=%s label=%s",
                        sid,
                        row.job_id,
                        label_job_id,
                    )
            if label_user_id:
                expected_u = normalize_user_id_label_value(row.user_id)
                if label_user_id not in (expected_u, str(row.user_id).strip()):
                    logger.warning(
                        "user_id label mismatch submission_id=%s db=%s label=%s",
                        sid,
                        row.user_id,
                        label_user_id,
                    )

            if (
                not deleted
                and str(rv or "") == str(row.k8s_resource_version or "")
                and row.status == new_status
                and (detail or None) == (row.status_detail or None)
                and err_payload is None
            ):
                return

            if row.status == "ready" and new_status == "running" and not deleted:
                return

            old_status = row.status
            already_had_workload_error = False
            if err_payload is not None:
                # Avoid duplicate workload_error events on repeated watch ticks.
                existing = session.scalars(
                    select(SubmissionEvent.event_type).where(
                        SubmissionEvent.submission_id == sid,
                        SubmissionEvent.event_type == "workload_error",
                    )
                ).first()
                already_had_workload_error = existing is not None

            row.status = new_status
            row.status_detail = detail
            if rv:
                row.k8s_resource_version = str(rv)
            self._touch(now, row)
            evt = "job_deleted" if deleted else f"watch_{new_status}"
            payload = watch_event_payload(
                job,
                label_job_id=label_job_id,
                status_detail=detail,
            )
            self._add_event(session, sid, evt, payload)
            if err_payload is not None and not already_had_workload_error:
                self._add_event(session, sid, "workload_error", err_payload)
            campaign_id = row.campaign_id
            if old_status != new_status:
                sync_usage_interval_on_status_change(
                    session, row, old_status=old_status, new_status=new_status, now=now
                )
            if campaign_id and old_status != new_status:
                self._rollup_submission_status_in_session(
                    session,
                    campaign_id,
                    old_status=old_status,
                    new_status=new_status,
                )
                self._maybe_finalize_campaign_terminal(session, campaign_id)

    def mark_cluster_job_missing(self, submission_id: str, reason: str) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Submission, submission_id)
            if row is None:
                return

            if row.status in ("succeeded", "failed", "unknown"):
                return

            old_status = row.status
            row.status = "unknown"
            row.status_detail = reason[:2000]
            self._touch(now, row)
            self._add_event(session, submission_id, "cluster_job_missing", {"reason": reason})
            if row.campaign_id and old_status != "unknown":
                self._rollup_submission_status_in_session(
                    session, row.campaign_id, old_status=old_status, new_status="unknown"
                )
                self._maybe_finalize_campaign_terminal(session, row.campaign_id)

    def mark_session_ready(self, submission_id: str) -> None:
        """Mark an ingress-backed interactive session ready to open (idempotent)."""
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Submission, submission_id)
            if row is None:
                logger.warning("mark_session_ready: unknown submission_id=%s", submission_id)
                return

            summary = row.payload_summary if isinstance(row.payload_summary, dict) else {}
            if not summary.get("needs_ingress"):
                logger.debug(
                    "mark_session_ready skipped submission_id=%s (needs_ingress=false)",
                    submission_id,
                )
                return

            if row.status == "ready":
                return

            if row.status not in ("running", "admitted"):
                logger.debug(
                    "mark_session_ready skipped submission_id=%s status=%s",
                    submission_id,
                    row.status,
                )
                return

            row.status = "ready"
            row.status_detail = None
            self._touch(now, row)
            self._add_event(
                session,
                submission_id,
                "session_ready",
                {"access_url": row.access_url},
            )

    def list_active_submission_ids(self, statuses: tuple[str, ...]) -> list[str]:
        with self._session() as session:
            stmt = select(Submission.submission_id).where(Submission.status.in_(statuses))
            return list(session.scalars(stmt).all())

    def campaign_id_for_submission(self, submission_id: str) -> Optional[str]:
        with self._session() as session:
            row = session.get(Submission, submission_id)
            return str(row.campaign_id) if row and row.campaign_id else None

    def _rollup_submission_status_in_session(
        self,
        session: Session,
        campaign_id: str,
        *,
        old_status: str,
        new_status: str,
    ) -> None:
        camp = session.get(Campaign, campaign_id)
        if camp is None:
            return
        counts = dict(camp.counts_json or {})
        self._counts_adjust(counts, old_status, -1)
        self._counts_adjust(counts, new_status, 1)
        camp.counts_json = counts
        self._touch(datetime.now(timezone.utc), camp)

    def _terminal_count(self, counts: dict[str, Any]) -> int:
        return sum(self._counts_get(counts, s) for s in TERMINAL_SUBMISSION_STATUSES)

    def _succeeded_count(self, counts: dict[str, Any]) -> int:
        return self._counts_get(counts, "succeeded")

    def _failure_like_count(self, counts: dict[str, Any]) -> int:
        return sum(self._counts_get(counts, s) for s in FAILURE_LIKE_STATUSES)

    def _maybe_finalize_campaign_terminal(self, session: Session, campaign_id: str) -> None:
        """Set campaign terminal status from Job outcomes and emit one digest notification."""
        camp = session.get(Campaign, campaign_id)
        if camp is None:
            return

        item_count = camp.item_count or 0
        if item_count <= 0:
            return

        counts = dict(camp.counts_json or {})
        terminal = self._terminal_count(counts)
        if terminal < item_count:
            return

        succeeded = self._succeeded_count(counts)
        failed_like = self._failure_like_count(counts)
        if succeeded <= 0 and failed_like >= item_count:
            new_status = "failed"
        elif failed_like > 0:
            new_status = "partial_failed"
        else:
            new_status = "completed"

        now = datetime.now(timezone.utc)
        if camp.status != new_status:
            camp.status = new_status
            self._touch(now, camp)

        self._ensure_campaign_terminal_notification(session, camp)

    def _ensure_campaign_terminal_notification(self, session: Session, camp: Campaign) -> None:
        dedupe = f"campaign_terminal:{camp.campaign_id}:{camp.status}"
        existing = session.scalar(
            select(UserNotification.id).where(UserNotification.dedupe_key == dedupe)
        )
        if existing is not None:
            return

        counts = dict(camp.counts_json or {})
        fail_count = self._counts_get(counts, "failed")
        item_count = camp.item_count or 0
        fail_pct = round(100.0 * fail_count / item_count, 1) if item_count else 0.0

        failed_rows = session.scalars(
            select(Submission)
            .where(
                Submission.campaign_id == camp.campaign_id,
                Submission.status == "failed",
            )
            .order_by(Submission.updated_at.desc())
            .limit(10)
        ).all()
        failed_sample = [
            {
                "job_id": r.job_id,
                "item_key": r.item_key,
                "status": r.status,
                "status_detail": r.status_detail,
            }
            for r in failed_rows
        ]

        subject = f"Campaign {camp.name}: {camp.status}"
        if fail_count:
            subject = f"Campaign {camp.name}: {camp.status} ({fail_count} failed)"

        body = {
            "campaign_id": camp.campaign_id,
            "name": camp.name,
            "status": camp.status,
            "item_count": item_count,
            "by_status": {k: int(v) for k, v in counts.items() if self._counts_get(counts, k)},
            "fail_count": fail_count,
            "fail_pct": fail_pct,
            "failed_sample": failed_sample,
            "portal_path": f"/campaigns/{camp.campaign_id}",
        }
        session.add(
            UserNotification(
                user_id=camp.user_id,
                tenant_id=camp.tenant_id,
                kind="campaign_terminal",
                subject=subject[:512],
                body_json=body,
                resource_type="campaign",
                resource_id=camp.campaign_id,
                dedupe_key=dedupe,
                created_at=datetime.now(timezone.utc),
            )
        )

    def ensure_campaign(self, envelope: dict[str, Any], *, cluster_id: str) -> None:
        campaign_id = str(envelope["campaign_id"])
        camp_meta = envelope.get("campaign") or {}
        template = envelope["template"]
        now = datetime.now(timezone.utc)
        project_id = envelope.get("project_id")
        if project_id is not None:
            project_id = str(project_id).strip() or None
        client_req = envelope.get("client_requested_project_id")
        if client_req is not None:
            client_req = str(client_req).strip() or None
        summary = {
            "kind": template.get("kind"),
            "name": template.get("name"),
            "image": template.get("image"),
            "gpu_count": effective_gpu_count(template),
        }
        with self._session() as session:
            row = session.get(Campaign, campaign_id)
            if row is not None:
                return
            row = Campaign(
                campaign_id=campaign_id,
                tenant_id=envelope["tenant_id"],
                user_id=envelope["user_id"],
                project_id=project_id,
                client_requested_project_id=client_req,
                name=str(camp_meta.get("name") or "campaign"),
                description=camp_meta.get("description"),
                status="accepted",
                item_count=envelope.get("item_count"),
                counts_json={},
                template_summary=summary,
                output_uri=camp_meta.get("output_uri"),
                manifest_uri=envelope.get("manifest_uri"),
                manifest_sha256=envelope.get("manifest_sha256"),
                cluster_id=cluster_id,
                created_at=now,
                updated_at=now,
            )
            session.add(row)

    def mark_campaign_expanding(self, campaign_id: str, *, item_count: int) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Campaign, campaign_id)
            if row is None:
                return
            row.status = "expanding"
            row.item_count = item_count
            self._touch(now, row)

    def count_campaign_submissions(self, campaign_id: str) -> int:
        with self._session() as session:
            stmt = select(Submission.submission_id).where(Submission.campaign_id == campaign_id)
            return len(list(session.scalars(stmt).all()))

    def campaign_has_jobset(self, campaign_id: str) -> bool:
        with self._session() as session:
            row = session.get(Campaign, campaign_id)
            return bool(row and row.k8s_jobset_name)

    def mark_campaign_jobset_created(
        self,
        campaign_id: str,
        *,
        jobset_name: str,
        jobset_uid: str,
        configmap_name: str,
        namespace: str,
        resource_version: Optional[str],
        queue_name: str,
        child_job_name: str,
    ) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            camp = session.get(Campaign, campaign_id)
            if camp is None:
                return
            camp.k8s_jobset_name = jobset_name
            camp.k8s_jobset_uid = jobset_uid
            camp.items_configmap_name = configmap_name
            self._touch(now, camp)

            stmt = select(Submission).where(Submission.campaign_id == campaign_id)
            for row in session.scalars(stmt).all():
                old_status = row.status
                row.status = "submitted_to_cluster"
                row.status_detail = None
                row.k8s_job_name = child_job_name
                row.k8s_namespace = namespace
                row.k8s_job_uid = jobset_uid
                row.k8s_resource_version = resource_version
                row.queue_name = queue_name
                self._touch(now, row)
                self._add_event(
                    session,
                    row.submission_id,
                    "k8s_jobset_create_ok",
                    {
                        "jobset_name": jobset_name,
                        "namespace": namespace,
                        "uid": jobset_uid,
                        "rv": resource_version,
                    },
                )
                if old_status != "submitted_to_cluster":
                    self._rollup_submission_status_in_session(
                        session,
                        campaign_id,
                        old_status=old_status,
                        new_status="submitted_to_cluster",
                    )

    def mark_campaign_jobset_create_failed(self, campaign_id: str, detail: str) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            camp = session.get(Campaign, campaign_id)
            if camp is None:
                return
            camp.status = "failed"
            self._touch(now, camp)
            stmt = select(Submission).where(Submission.campaign_id == campaign_id)
            for row in session.scalars(stmt).all():
                if row.status in TERMINAL_SUBMISSION_STATUSES:
                    continue
                old = row.status
                row.status = "failed"
                row.status_detail = detail[:2000]
                self._touch(now, row)
                self._add_event(
                    session,
                    row.submission_id,
                    "k8s_jobset_create_err",
                    {"error": detail[:4000]},
                )
                if old != "failed":
                    self._rollup_submission_status_in_session(
                        session, campaign_id, old_status=old, new_status="failed"
                    )
            self._maybe_finalize_campaign_terminal(session, campaign_id)

    def list_campaign_manifest_entries(self, campaign_id: str) -> list[dict[str, Any]]:
        """Submissions for JobSet resume, ordered by completion_index."""
        with self._session() as session:
            rows = session.scalars(
                select(Submission)
                .where(Submission.campaign_id == campaign_id)
                .order_by(Submission.completion_index.asc().nulls_last(), Submission.created_at.asc())
            ).all()
            out: list[dict[str, Any]] = []
            for row in rows:
                if row.completion_index is None or not row.item_key:
                    continue
                out.append(
                    {
                        "completion_index": int(row.completion_index),
                        "item": {"item_key": row.item_key},
                        "submission_id": row.submission_id,
                        "job_id": row.job_id,
                    }
                )
            return out

    def submission_id_for_campaign_index(self, campaign_id: str, completion_index: int) -> Optional[str]:
        with self._session() as session:
            stmt = select(Submission.submission_id).where(
                Submission.campaign_id == campaign_id,
                Submission.completion_index == completion_index,
            )
            return session.scalar(stmt)

    def apply_campaign_indexed_pod_status(
        self,
        *,
        campaign_id: str,
        completion_index: int,
        new_status: str,
        status_detail: Optional[str] = None,
    ) -> None:
        sid = self.submission_id_for_campaign_index(campaign_id, completion_index)
        if not sid:
            logger.debug(
                "indexed pod status: no submission campaign_id=%s index=%s",
                campaign_id,
                completion_index,
            )
            return
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Submission, sid)
            if row is None:
                return
            if row.status == new_status and (status_detail or None) == (row.status_detail or None):
                return
            if row.status in TERMINAL_SUBMISSION_STATUSES and new_status not in TERMINAL_SUBMISSION_STATUSES:
                return
            old_status = row.status
            row.status = new_status
            row.status_detail = status_detail
            self._touch(now, row)
            self._add_event(
                session,
                sid,
                f"indexed_pod_{new_status}",
                {"completion_index": completion_index},
            )
            if row.campaign_id and old_status != new_status:
                self._rollup_submission_status_in_session(
                    session, row.campaign_id, old_status=old_status, new_status=new_status
                )
                self._maybe_finalize_campaign_terminal(session, row.campaign_id)

    def apply_campaign_indexed_job_watch(
        self,
        job: Any,
        *,
        deleted: bool = False,
    ) -> None:
        from kubernetes.client import V1Job

        from hammrly_orchestrator.k8s.labels import (
            LABEL_CAMPAIGN_ID,
            LABEL_CAMPAIGN_JOBSET,
            VALUE_CAMPAIGN_JOBSET_INDEXED,
        )

        if not isinstance(job, V1Job):
            return
        labels = (job.metadata.labels or {}) if job.metadata else {}
        campaign_id = labels.get(LABEL_CAMPAIGN_ID)
        if not campaign_id or labels.get(LABEL_CAMPAIGN_JOBSET) != VALUE_CAMPAIGN_JOBSET_INDEXED:
            return
        if labels.get(LABEL_SUBMISSION_ID):
            return

        if deleted:
            stmt_cids: list[str] = []
            with self._session() as session:
                rows = session.scalars(
                    select(Submission.submission_id).where(
                        Submission.campaign_id == campaign_id,
                        Submission.status.notin_(tuple(TERMINAL_SUBMISSION_STATUSES)),
                    )
                ).all()
                stmt_cids = list(rows)
            for sid in stmt_cids:
                self.mark_cluster_job_missing(sid, reason="indexed campaign Job deleted in cluster")
            return

        new_status, detail = map_job_to_submission_status(job)
        if new_status not in ("admitted", "submitted_to_cluster"):
            return
        now = datetime.now(timezone.utc)
        with self._session() as session:
            for row in session.scalars(
                select(Submission).where(
                    Submission.campaign_id == campaign_id,
                    Submission.status == "submitted_to_cluster",
                )
            ).all():
                if new_status == row.status:
                    continue
                old_status = row.status
                row.status = new_status
                row.status_detail = detail
                self._touch(now, row)
                self._add_event(session, row.submission_id, f"watch_{new_status}", {"bulk": True})
                self._rollup_submission_status_in_session(
                    session, campaign_id, old_status=old_status, new_status=new_status
                )

    def submission_exists_for_campaign_item(self, campaign_id: str, item_key: str) -> bool:
        with self._session() as session:
            stmt = select(Submission.submission_id).where(
                Submission.campaign_id == campaign_id,
                Submission.item_key == item_key,
            )
            return session.scalar(stmt) is not None

    def adjust_campaign_status_count(self, campaign_id: str, status: str, delta: int) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Campaign, campaign_id)
            if row is None:
                return
            counts = dict(row.counts_json or {})
            self._counts_adjust(counts, status, delta)
            row.counts_json = counts
            if row.status == "accepted":
                row.status = "active"
            self._touch(now, row)

    def transition_campaign_submission_status(
        self,
        campaign_id: str,
        submission_id: str,
        *,
        old_status: str,
        new_status: str,
    ) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            sub = session.get(Submission, submission_id)
            if sub is None or sub.campaign_id != campaign_id:
                return
            if sub.status != new_status:
                sub.status = new_status
                self._touch(now, sub)
            self._rollup_submission_status_in_session(
                session, campaign_id, old_status=old_status, new_status=new_status
            )
            self._maybe_finalize_campaign_terminal(session, campaign_id)

    def record_campaign_item_failed(self, campaign_id: str, *, item_key: str, detail: str) -> None:
        """Record an expansion-time item failure as a durable failed submission."""
        now = datetime.now(timezone.utc)
        submission_id = str(uuid.uuid4())
        job_id = str(uuid.uuid4())
        with self._session() as session:
            camp = session.get(Campaign, campaign_id)
            if camp is None:
                return
            existing = session.scalar(
                select(Submission.submission_id).where(
                    Submission.campaign_id == campaign_id,
                    Submission.item_key == item_key,
                )
            )
            if existing is not None:
                return

            summary = dict(camp.template_summary or {})
            summary.setdefault("kind", "headless")
            row = Submission(
                submission_id=submission_id,
                job_id=job_id,
                tenant_id=camp.tenant_id,
                project_id=camp.project_id,
                user_id=camp.user_id,
                status="failed",
                status_detail=(detail or "campaign item expansion failed")[:2000],
                queue_name="n/a",
                priority=None,
                gpu_count=int(summary.get("gpu_count") or 0),
                cluster_id=camp.cluster_id,
                payload_summary=summary,
                campaign_id=campaign_id,
                item_key=item_key,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            self._add_event(
                session,
                submission_id,
                "campaign_item_failed",
                {"item_key": item_key, "error": (detail or "")[:4000]},
            )
            counts = dict(camp.counts_json or {})
            self._counts_adjust(counts, "failed", 1)
            camp.counts_json = counts
            if camp.status in ("accepted", "expanding"):
                camp.status = "active"
            self._touch(now, camp)
            self._maybe_finalize_campaign_terminal(session, campaign_id)

    def finalize_campaign_expansion(self, campaign_id: str) -> None:
        """Mark expansion finished. Terminal status is deferred to Job outcomes."""
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Campaign, campaign_id)
            if row is None:
                return
            if row.status in ("accepted", "expanding"):
                row.status = "active"
            self._touch(now, row)
            # If every item already failed during expansion, roll up immediately.
            self._maybe_finalize_campaign_terminal(session, campaign_id)

    def mark_k8s_create_failed(self, submission_id: str, detail: str) -> None:
        now = datetime.now(timezone.utc)
        with self._session() as session:
            row = session.get(Submission, submission_id)
            if row is None:
                logger.warning("mark_k8s_create_failed: unknown submission_id=%s", submission_id)
                return
            old_status = row.status
            row.status = "failed"
            row.status_detail = detail[:2000]
            self._touch(now, row)
            self._add_event(
                session,
                submission_id,
                "k8s_create_err",
                {
                    "error": detail[:4000],
                    "reason": "k8s_create_failed",
                    "message": detail[:1000],
                },
            )
            if row.campaign_id and old_status != "failed":
                self._rollup_submission_status_in_session(
                    session, row.campaign_id, old_status=old_status, new_status="failed"
                )
                self._maybe_finalize_campaign_terminal(session, row.campaign_id)
