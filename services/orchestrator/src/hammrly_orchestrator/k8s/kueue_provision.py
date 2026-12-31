from __future__ import annotations

import logging
from typing import Any, Optional

from kubernetes.client import ApiException, CustomObjectsApi

from hammrly_orchestrator.config import Settings
from hammrly_orchestrator.k8s.kueue_routing import cluster_queue_name_for_envelope, resolve_kueue_local_queue

logger = logging.getLogger(__name__)

KUEUE_GROUP = "kueue.x-k8s.io"
# Prefer v1beta1 (widely deployed); cluster may serve other versions.
KUEUE_VERSION = "v1beta1"


class KueueProvisioner:
    """Best-effort Kueue object creation according to HAMMRLY_KUEUE_PROVISIONING_MODE."""

    def __init__(self, settings: Settings, custom_api: Optional[CustomObjectsApi] = None) -> None:
        self._settings = settings
        self._api = custom_api

    def ensure_for_envelope(self, envelope: dict[str, Any], *, namespace: str) -> None:
        mode = self._settings.kueue_provisioning_mode.strip().lower()
        if mode == "labels_only":
            return
        if self._api is None:
            logger.debug("Kueue provisioner skipped (no CustomObjectsApi)")
            return

        lq_name = resolve_kueue_local_queue(self._settings, envelope)
        cq_name = cluster_queue_name_for_envelope(self._settings, envelope)

        if mode == "full":
            self._ensure_cluster_queue(cq_name, envelope)

        if mode in ("full", "localqueue_only"):
            self._ensure_local_queue(lq_name, cq_name, namespace)

    def _ensure_cluster_queue(self, name: str, envelope: dict[str, Any]) -> None:
        assert self._api is not None
        body: dict[str, Any] = {
            "apiVersion": f"{KUEUE_GROUP}/{KUEUE_VERSION}",
            "kind": "ClusterQueue",
            "metadata": {"name": name},
            "spec": {
                "namespaceSelector": {},
                "resourceGroups": [],
            },
        }
        cohort = (self._settings.kueue_tenant_cohort_name or "").strip()
        if cohort:
            body["spec"]["cohort"] = cohort
        try:
            self._api.create_cluster_custom_object(
                group=KUEUE_GROUP,
                version=KUEUE_VERSION,
                plural="clusterqueues",
                body=body,
            )
            logger.info("Created ClusterQueue %r", name)
        except ApiException as e:
            if e.status == 409:
                return
            if e.status == 403:
                logger.warning("Forbidden creating ClusterQueue %r (mode=full)", name)
                return
            logger.warning("ClusterQueue create failed name=%s status=%s", name, e.status)

    def _ensure_local_queue(self, name: str, cluster_queue: str, namespace: str) -> None:
        assert self._api is not None
        body = {
            "apiVersion": f"{KUEUE_GROUP}/{KUEUE_VERSION}",
            "kind": "LocalQueue",
            "metadata": {"name": name, "namespace": namespace},
            "spec": {"clusterQueue": cluster_queue},
        }
        try:
            self._api.create_namespaced_custom_object(
                group=KUEUE_GROUP,
                version=KUEUE_VERSION,
                namespace=namespace,
                plural="localqueues",
                body=body,
            )
            logger.info("Created LocalQueue %r in %r", name, namespace)
        except ApiException as e:
            if e.status == 409:
                return
            if e.status == 403:
                logger.warning("Forbidden creating LocalQueue %r ns=%s", name, namespace)
                return
            logger.warning("LocalQueue create failed name=%s status=%s", name, e.status)