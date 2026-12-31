from __future__ import annotations

import json
from typing import Any, Optional


def read_localqueue_quota(redis_client: Any, localqueue_name: str) -> Optional[dict[str, Any]]:
    if redis_client is None:
        return None
    key = f"hammrly:quota:localqueue:{localqueue_name}"
    raw = redis_client.get(key)
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def read_clusterqueue_quota(redis_client: Any, clusterqueue_name: str) -> Optional[dict[str, Any]]:
    if redis_client is None:
        return None
    key = f"hammrly:quota:clusterqueue:{clusterqueue_name}"
    raw = redis_client.get(key)
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None