"""Thread-safe in-process telemetry and operational counters for Aegis backend."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import threading
from typing import Any, Optional


_LOCK = threading.Lock()
_COUNTERS: dict[str, int] = defaultdict(int)
_GAUGES: dict[str, float] = {}
_LATENCY_SUM: dict[str, float] = defaultdict(float)
_LATENCY_COUNT: dict[str, int] = defaultdict(int)
_OUTCOMES: dict[str, int] = defaultdict(int)
_APPROVALS: dict[str, int] = defaultdict(int)
_RESUMES: dict[str, int] = defaultdict(int)


def _label_key(name: str, labels: Optional[dict[str, str]] = None) -> str:
    if not labels:
        return name
    parts = ",".join(f"{k}={labels[k]}" for k in sorted(labels))
    return f"{name}{{{parts}}}"


def record_metric(name: str, value: int = 1, labels: Optional[dict[str, str]] = None) -> None:
    """Increment a labeled metric counter."""
    key = _label_key(name, labels)
    with _LOCK:
        _COUNTERS[key] += int(value)


def set_gauge(name: str, value: float, labels: Optional[dict[str, str]] = None) -> None:
    """Set a labeled gauge metric."""
    key = _label_key(name, labels)
    with _LOCK:
        _GAUGES[key] = float(value)


def record_latency(name: str, duration_ms: float, labels: Optional[dict[str, str]] = None) -> None:
    """Record a latency observation (sum + count) for Prometheus/JSON export."""
    key = _label_key(name, labels)
    with _LOCK:
        _LATENCY_SUM[key] += float(duration_ms)
        _LATENCY_COUNT[key] += 1


def increment_outcome(outcome: str, *, block_kind: str = "NONE", status: str = "") -> None:
    """Record an execution outcome and optional block_kind/status counter."""
    norm_outcome = str(outcome or "UNKNOWN").upper()
    norm_block = str(block_kind or "NONE").upper()
    with _LOCK:
        _OUTCOMES[norm_outcome] += 1
        _COUNTERS[f"execution.outcome{{outcome={norm_outcome}}}"] += 1
        if norm_block != "NONE":
            _COUNTERS[f"execution.block{{block_kind={norm_block}}}"] += 1
        if status:
            _COUNTERS[f"execution.status{{status={str(status).upper()}}}"] += 1


def increment_approval(event: str, *, approval_kind: str = "TOOL_APPROVAL", decision: str = "") -> None:
    """Record approval creation, expiry, cancellation, or decision."""
    ev = str(event or "unknown").lower()
    kind = str(approval_kind or "TOOL_APPROVAL").upper()
    with _LOCK:
        _APPROVALS[f"{ev}:{kind}"] += 1
        _COUNTERS[f"approval.{ev}{{kind={kind}}}"] += 1
        if decision:
            _COUNTERS[f"approval.decision{{kind={kind},decision={decision.upper()}}}"] += 1


def increment_resume(state: str, *, approval_kind: str = "") -> None:
    """Record parked resume lifecycle state transitions."""
    norm = str(state or "UNKNOWN").upper()
    kind = str(approval_kind or "UNKNOWN").upper()
    with _LOCK:
        _RESUMES[norm] += 1
        _COUNTERS[f"approval.resume{{state={norm},kind={kind}}}"] += 1


def get_metrics_snapshot() -> dict[str, Any]:
    """Return a point-in-time JSON-serializable copy of collected metrics."""
    with _LOCK:
        return {
            "outcomes": dict(_OUTCOMES),
            "approvals": dict(_APPROVALS),
            "resumes": dict(_RESUMES),
            "counters": dict(_COUNTERS),
            "gauges": dict(_GAUGES),
            "latency_sum_ms": dict(_LATENCY_SUM),
            "latency_count": dict(_LATENCY_COUNT),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }


def export_prometheus_text() -> str:
    """Render collected counters, gauges, and latency summaries in Prometheus text format."""
    lines: list[str] = []
    with _LOCK:
        for k, v in sorted(_COUNTERS.items()):
            prom_name = k.split("{", 1)[0].replace(".", "_")
            suffix = k[len(k.split("{", 1)[0]):] if "{" in k else ""
            if suffix:
                # Quote label values for valid Prometheus exposition
                inner = suffix[1:-1]
                quoted = ",".join(
                    f'{part.split("=", 1)[0]}="{part.split("=", 1)[1]}"'
                    for part in inner.split(",")
                    if "=" in part
                )
                lines.append(f"{prom_name}{{{quoted}}} {v}")
            else:
                lines.append(f"{prom_name} {v}")
        for k, v in sorted(_GAUGES.items()):
            prom_name = k.split("{", 1)[0].replace(".", "_")
            lines.append(f"{prom_name} {v}")
        for k, total in sorted(_LATENCY_SUM.items()):
            base = k.split("{", 1)[0].replace(".", "_")
            cnt = _LATENCY_COUNT.get(k, 0)
            lines.append(f"{base}_sum {total:.3f}")
            lines.append(f"{base}_count {cnt}")
    return "\n".join(lines) + ("\n" if lines else "")


def reset_metrics() -> None:
    """Reset in-process counters (intended for unit/integration tests)."""
    with _LOCK:
        _COUNTERS.clear()
        _GAUGES.clear()
        _LATENCY_SUM.clear()
        _LATENCY_COUNT.clear()
        _OUTCOMES.clear()
        _APPROVALS.clear()
        _RESUMES.clear()
