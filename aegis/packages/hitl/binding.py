"""Canonical action-hash binding, preview scrubbing, and approval receipt verification."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
from typing import Any, Optional

from ..policy.base import ApprovalIntegrityError

_SENSITIVE_KEY_RE = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|credential|private[_-]?key|authorization)",
    re.IGNORECASE,
)
_SECRET_VAL_PATTERNS = (
    (re.compile(r"\b(gsk_|sk-|hf_|AIzaSy|nvapi-|pypi-|xox[baprs]-)[A-Za-z0-9_\-]{8,}"), "[REDACTED_KEY]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"-----BEGIN\s+[A-Z ]+KEY-----[\s\S]*?(?:-----END[^-]+-----|$)", re.IGNORECASE), "[REDACTED_KEY]"),
)


def canonical_args_json(args: Optional[dict[str, Any]]) -> str:
    """Serialize tool arguments deterministically so hashes match backend binding."""
    return json.dumps(args or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def compute_args_hash(tool_name: str, args: Optional[dict[str, Any]]) -> str:
    """Compute SHA-256 over `tool_name + NUL + canonical_args_json(args)`."""
    payload = f"{tool_name}\0{canonical_args_json(args)}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def build_idempotency_key(execution_id: str, tool_call_id: str, args_hash: str) -> str:
    """Build deterministic per-tool-call idempotency key for safe retries."""
    raw = f"{execution_id}:{tool_call_id}:{args_hash}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:40]


def scrub_args_preview(data: Any) -> Any:
    """Scrub secrets and cap size of arguments before sending preview to dashboard."""
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for k, v in data.items():
            ks = str(k)
            if _SENSITIVE_KEY_RE.search(ks):
                out[ks] = "[REDACTED]"
            else:
                out[ks] = scrub_args_preview(v)
        return out
    if isinstance(data, list):
        return [scrub_args_preview(item) for item in data[:25]]
    if isinstance(data, str):
        cleaned = data
        for pat, repl in _SECRET_VAL_PATTERNS:
            cleaned = pat.sub(repl, cleaned)
        if len(cleaned) > 300:
            return cleaned[:297] + "..."
        return cleaned
    return data


def _parse_iso_utc(raw: str) -> datetime:
    norm = str(raw).strip()
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    dt = datetime.fromisoformat(norm)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


@dataclass(slots=True)
class ApprovalTicketRequest:
    """Client-side descriptor for a single pending tool approval ticket."""

    execution_id: str
    session_id: str
    tool_call_id: str
    tool_name: str
    args: dict[str, Any]
    client_nonce: str
    risk_level: str = "HIGH"
    risk_score: float = 0.8
    reason: str = ""
    policy_rules: list[str] = field(default_factory=list)
    ttl_seconds: int = 300
    batch_id: Optional[str] = None

    @property
    def args_hash(self) -> str:
        return compute_args_hash(self.tool_name, self.args)

    @property
    def idempotency_key(self) -> str:
        return build_idempotency_key(self.execution_id, self.tool_call_id, self.args_hash)

    def to_payload(self) -> dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "session_id": self.session_id,
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "args_hash": self.args_hash,
            "args_preview": scrub_args_preview(self.args),
            "client_nonce": self.client_nonce,
            "idempotency_key": self.idempotency_key,
            "risk_level": self.risk_level,
            "risk_score": self.risk_score,
            "reason": self.reason,
            "policy_rules": list(self.policy_rules),
            "ttl_seconds": self.ttl_seconds,
            "batch_id": self.batch_id,
        }


@dataclass(slots=True)
class ApprovalGrant:
    """Verified approval grant bound strictly to one tool call and argument hash."""

    approval_id: str
    execution_id: str
    session_id: str
    tool_call_id: str
    tool_name: str
    args_hash: str
    client_nonce: str
    decided_by: Optional[str]
    decided_at: Optional[str]
    expires_at: str
    receipt_signature: str

    @classmethod
    def from_backend_record(cls, record: dict[str, Any]) -> "ApprovalGrant":
        receipt = record.get("receipt") or {}
        if not isinstance(receipt, dict) or not receipt:
            raise ApprovalIntegrityError("Approved record is missing cryptographic receipt")
        return cls(
            approval_id=str(receipt.get("approval_id") or record.get("approval_id") or ""),
            execution_id=str(receipt.get("execution_id") or ""),
            session_id=str(receipt.get("session_id") or ""),
            tool_call_id=str(receipt.get("tool_call_id") or ""),
            tool_name=str(receipt.get("tool_name") or ""),
            args_hash=str(receipt.get("args_hash") or "").lower(),
            client_nonce=str(receipt.get("client_nonce") or ""),
            decided_by=receipt.get("decided_by") or record.get("decided_by"),
            decided_at=receipt.get("decided_at") or record.get("decided_at"),
            expires_at=str(receipt.get("expires_at") or record.get("expires_at") or ""),
            receipt_signature=str(receipt.get("signature") or ""),
        )

    def verify_against(
        self,
        tool_name: str,
        args: Optional[dict[str, Any]],
        *,
        execution_id: str,
        tool_call_id: str,
        expected_nonce: str,
        now: Optional[datetime] = None,
    ) -> None:
        """Fail closed if receipt fields, nonce, canonical args hash, or expiry fail checks."""
        if not self.approval_id or not self.receipt_signature:
            raise ApprovalIntegrityError("Approval receipt missing approval_id or signature")
        if self.tool_name != tool_name:
            raise ApprovalIntegrityError(
                f"Receipt tool mismatch: expected '{tool_name}', got '{self.tool_name}'"
            )
        expected_hash = compute_args_hash(tool_name, args)
        if not hmac.compare_digest(self.args_hash.lower(), expected_hash.lower()):
            raise ApprovalIntegrityError(
                f"Receipt args_hash mismatch for '{tool_name}': arguments changed after approval"
            )
        if self.execution_id != execution_id:
            raise ApprovalIntegrityError(
                f"Receipt execution_id mismatch: expected '{execution_id}', got '{self.execution_id}'"
            )
        if self.tool_call_id != tool_call_id:
            raise ApprovalIntegrityError(
                f"Receipt tool_call_id mismatch: expected '{tool_call_id}', got '{self.tool_call_id}'"
            )
        if not hmac.compare_digest(self.client_nonce, expected_nonce):
            raise ApprovalIntegrityError("Receipt client_nonce mismatch")
        if not self.expires_at:
            raise ApprovalIntegrityError("Receipt missing expires_at timestamp")

        check_now = now or datetime.now(timezone.utc)
        try:
            exp_dt = _parse_iso_utc(self.expires_at)
        except Exception as exc:
            raise ApprovalIntegrityError(f"Invalid receipt expires_at timestamp: {exc}") from exc
        if exp_dt <= check_now:
            raise ApprovalIntegrityError("Approval receipt has already expired")
