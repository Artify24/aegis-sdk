"""Thread-safe in-process telemetry and operational counters for Aegis backend."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import threading
from typing import Any, Optional


_LOCK = threading.Lock()
_COUNTERS: dict[str, int] = defaultdict(int)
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
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }


def reset_metrics() -> None:
    """Reset in-process counters (intended for unit/integration tests)."""
    with _LOCK:
        _COUNTERS.clear()
        _OUTCOMES.clear()
        _APPROVALS.clear()
        _RESUMES.clear()
