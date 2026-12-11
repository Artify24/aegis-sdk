"""Structured JSON logging with correlation contextvars and secret redaction."""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import re
from typing import Any, Optional

_CORRELATION_CTX: ContextVar[dict[str, str]] = ContextVar("aegis_log_correlation", default={})

CORRELATION_FIELDS = (
    "request_id",
    "workspace_id",
    "project_id",
    "session_id",
    "execution_id",
    "batch_id",
    "approval_id",
    "agent_name",
)

_REDACT_PATTERNS = (
    (re.compile(r"\b(gsk_|sk-|hf_|AIzaSy|nvapi-|pypi-|xox[baprs]-)[A-Za-z0-9_\-]{8,}"), "[REDACTED_KEY]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.I), "Bearer [REDACTED]"),
    (re.compile(r"\b((?:mongodb(?:\+srv)?|rediss?|postgres(?:ql)?)://[^:\s/]+:)[^@\s/]+(@)", re.I), r"\1[REDACTED]\2"),
)


def _scrub(text: str) -> str:
    out = text
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def set_log_correlation(**fields: Optional[str]) -> Any:
    current = dict(_CORRELATION_CTX.get() or {})
    for k in CORRELATION_FIELDS:
        if k in fields and fields[k] is not None:
            current[k] = str(fields[k])
    return _CORRELATION_CTX.set(current)


def reset_log_correlation(token: Any) -> None:
    _CORRELATION_CTX.reset(token)


def get_log_correlation() -> dict[str, str]:
    return dict(_CORRELATION_CTX.get() or {})


class JsonStructuredFormatter(logging.Formatter):
    """Format log records as single-line JSON with correlation fields and secret scrubbing."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": _scrub(record.getMessage()),
        }
        ctx = get_log_correlation()
        for k in CORRELATION_FIELDS:
            val = getattr(record, k, None) or ctx.get(k)
            if val:
                payload[k] = str(val)
        if record.exc_info:
            payload["exception"] = _scrub(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_structured_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonStructuredFormatter())
    root.handlers = [handler]
