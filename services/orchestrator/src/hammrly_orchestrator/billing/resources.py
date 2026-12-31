from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Optional, Tuple

from hammrly_orchestrator.k8s.pod_spec import effective_gpu_count

_CPU_M_RE = re.compile(r"^(\d+)m$", re.IGNORECASE)
_CPU_DEC_RE = re.compile(r"^(\d+(?:\.\d*)?|\.\d+)$")
_MEM_SUF = {
    "ki": 1024,
    "mi": 1024**2,
    "gi": 1024**3,
    "ti": 1024**4,
    "k": 1000,
    "m": 1000**2,
    "g": 1000**3,
    "t": 1000**4,
}


def parse_cpu_millicores(value: str) -> int:
    v = str(value).strip()
    m = _CPU_M_RE.match(v)
    if m:
        return int(m.group(1))
    m = _CPU_DEC_RE.match(v)
    if m:
        return int(Decimal(m.group(1)) * 1000)
    raise ValueError(f"invalid cpu quantity: {value!r}")


def parse_memory_bytes(value: str) -> int:
    v = str(value).strip()
    if not v:
        raise ValueError("empty memory quantity")
    try:
        if v[-2:].lower() in _MEM_SUF:
            num = Decimal(v[:-2])
            mult = _MEM_SUF[v[-2:].lower()]
            return int(num * mult)
        if v[-1].lower() in ("k", "m", "g", "t"):
            num = Decimal(v[:-1])
            mult = _MEM_SUF[v[-1].lower()]
            return int(num * mult)
        return int(Decimal(v))
    except (InvalidOperation, ValueError) as e:
        raise ValueError(f"invalid memory quantity: {value!r}") from e


def billing_snapshot_from_workload(workload: dict[str, Any]) -> Tuple[int, int, int]:
    """Return (cpu_millicores, memory_bytes, gpu_count) for workload container requests."""
    resources = workload.get("resources")
    if not isinstance(resources, dict):
        resources = {}
    cpu_raw = resources.get("cpu")
    mem_raw = resources.get("memory")
    cpu = parse_cpu_millicores(str(cpu_raw)) if cpu_raw else 0
    mem = parse_memory_bytes(str(mem_raw)) if mem_raw else 0
    gpu = effective_gpu_count(workload)
    return cpu, mem, gpu