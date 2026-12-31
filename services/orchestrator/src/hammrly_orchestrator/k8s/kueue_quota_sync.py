from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Optional

import redis
from kubernetes import client, config
from kubernetes.client import CustomObjectsApi
from kubernetes.config import ConfigException

from hammrly_orchestrator.config import Settings

logger = logging.getLogger(__name__)

KUEUE_GROUP = "kueue.x-k8s.io"
KUEUE_VERSION = "v1beta1"


def _redis_key_localqueue(name: str) -> str:
    return f"hammrly:quota:localqueue:{name}"


def _redis_key_clusterqueue(name: str) -> str:
    return f"hammrly:quota:clusterqueue:{name}"


def _snapshot_from_local_queue(body: dict[str, Any]) -> dict[str, Any]:
    status = body.get("status") or {}
    return {
        "name": body.get("metadata", {}).get("name"),
        "pending_workloads": status.get("pendingWorkloads"),
        "admitted_workloads": status.get("admittedWorkloads"),
        "flavors_usage": status.get("flavorsUsage"),
        "flavors_reservation": status.get("flavorsReservation"),
    }


def sync_once(settings: Settings, redis_client: redis.Redis, api: CustomObjectsApi) -> None:
    ttl = max(settings.kueue_quota_sync_interval_sec * 2, 60)
    ns = settings.k8s_namespace
    try:
        lqs = api.list_namespaced_custom_object(
            group=KUEUE_GROUP,
            version=KUEUE_VERSION,
            namespace=ns,
            plural="localqueues",
        )
        for item in lqs.get("items") or []:
            name = (item.get("metadata") or {}).get("name")
            if not name:
                continue
            snap = _snapshot_from_local_queue(item)
            redis_client.set(_redis_key_localqueue(name), json.dumps(snap).encode("utf-8"), ex=ttl)
    except Exception:
        logger.debug("LocalQueue list for quota sync failed", exc_info=True)

    try:
        cqs = api.list_cluster_custom_object(
            group=KUEUE_GROUP,
            version=KUEUE_VERSION,
            plural="clusterqueues",
        )
        for item in cqs.get("items") or []:
            meta = item.get("metadata") or {}
            name = meta.get("name")
            if not name:
                continue
            status = item.get("status") or {}
            spec = item.get("spec") or {}
            snap = {
                "name": name,
                "cohort": spec.get("cohort"),
                "flavors_usage": status.get("flavorsUsage"),
                "flavors_reservation": status.get("flavorsReservation"),
            }
            redis_client.set(_redis_key_clusterqueue(name), json.dumps(snap).encode("utf-8"), ex=ttl)
    except Exception:
        logger.debug("ClusterQueue list for quota sync failed", exc_info=True)


def _configure_k8s(settings: Settings) -> Optional[CustomObjectsApi]:
    try:
        config.load_incluster_config()
    except ConfigException:
        path = settings.k8s_kubeconfig_path
        if path:
            config.load_kube_config(config_file=path)
        else:
            config.load_kube_config()
    return CustomObjectsApi()


def start_kueue_quota_sync_background(
    settings: Settings,
    redis_client: redis.Redis,
    shutdown: threading.Event,
) -> None:
    if not settings.kueue_quota_sync_enabled:
        return
    if not settings.k8s_submit_enabled:
        return

    def loop() -> None:
        api: Optional[CustomObjectsApi] = None
        while not shutdown.is_set():
            try:
                if api is None:
                    api = _configure_k8s(settings)
                sync_once(settings, redis_client, api)
            except Exception:
                logger.warning("Kueue quota sync iteration failed", exc_info=True)
                api = None
            shutdown.wait(timeout=float(settings.kueue_quota_sync_interval_sec))

    threading.Thread(target=loop, name="kueue-quota-sync", daemon=True).start()