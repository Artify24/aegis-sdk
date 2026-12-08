"""Canonical action-hash binding, preview scrubbing, and Ed25519 receipt verification."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any, Mapping, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ..policy.base import ApprovalIntegrityError

RECEIPT_DOMAIN_SEPARATOR = b"aegis.approval.receipt.v1"
RECEIPT_V2_DOMAIN_SEPARATOR = b"aegis.approval.receipt.v2"
RECEIPT_SIGNATURE_ALGORITHM = "Ed25519"
SIGNED_RECEIPT_FIELDS = (
    "approval_id",
    "execution_id",
    "project_id",
    "workspace_id",
    "session_id",
    "tool_call_id",
    "tool_name",
    "args_hash",
    "client_nonce",
    "decided_by",
    "decided_at",
    "expires_at",
)
SIGNED_RECEIPT_V2_FIELDS = (
    *SIGNED_RECEIPT_FIELDS,
    "receipt_version",
    "approval_kind",
    "action_scope",
    "policy_id",
    "security_block_id",
    "prompt_hash",
    "decided_by_role",
    "override_acknowledged",
)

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


def _decode_b64url(raw: str) -> bytes:
    cleaned = str(raw or "").strip()
    if not cleaned:
        raise ValueError("Empty base64url input")
    padding = "=" * (-len(cleaned) % 4)
    return base64.urlsafe_b64decode((cleaned + padding).encode("ascii"))


def parse_ed25519_public_key(raw: str) -> Ed25519PublicKey:
    """Parse an Ed25519 public key from PEM or base64url/base64 32-byte raw key."""
    val = str(raw or "").strip()
    if not val:
        raise ApprovalIntegrityError("Approval verification public key is empty")
    if "\\n" in val and "-----BEGIN" in val:
        val = val.replace("\\n", "\n")
    try:
        if "-----BEGIN" in val:
            loaded = serialization.load_pem_public_key(val.encode("utf-8"))
            if not isinstance(loaded, Ed25519PublicKey):
                raise ApprovalIntegrityError("Configured public key is not an Ed25519 key")
            return loaded
        raw_bytes = _decode_b64url(val)
        return Ed25519PublicKey.from_public_bytes(raw_bytes)
    except ApprovalIntegrityError:
        raise
    except Exception as exc:
        raise ApprovalIntegrityError(f"Invalid Ed25519 approval public key: {exc}") from exc


def load_approval_public_keys(
    explicit_keys: Optional[Mapping[str, str]] = None,
) -> dict[str, str]:
    """Load `{key_id: public_key}` map from file env, JSON env, and explicit mapping."""
    merged: dict[str, str] = {}

    file_path = os.getenv("AEGIS_APPROVAL_PUBLIC_KEYS_FILE")
    if file_path and str(file_path).strip():
        p = Path(str(file_path).strip())
        if not p.is_file():
            raise ApprovalIntegrityError(
                f"AEGIS_APPROVAL_PUBLIC_KEYS_FILE does not exist: {p}"
            )
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ApprovalIntegrityError(
                f"Failed to parse AEGIS_APPROVAL_PUBLIC_KEYS_FILE '{p}': {exc}"
            ) from exc
        if not isinstance(loaded, dict):
            raise ApprovalIntegrityError("AEGIS_APPROVAL_PUBLIC_KEYS_FILE must contain a JSON object")
        for k, v in loaded.items():
            if str(k).strip() and str(v).strip():
                merged[str(k).strip()] = str(v).strip()

    env_json = os.getenv("AEGIS_APPROVAL_PUBLIC_KEYS")
    if env_json and str(env_json).strip():
        try:
            loaded = json.loads(str(env_json).strip())
        except Exception as exc:
            raise ApprovalIntegrityError(
                f"Failed to parse AEGIS_APPROVAL_PUBLIC_KEYS JSON: {exc}"
            ) from exc
        if not isinstance(loaded, dict):
            raise ApprovalIntegrityError("AEGIS_APPROVAL_PUBLIC_KEYS must be a JSON object")
        for k, v in loaded.items():
            if str(k).strip() and str(v).strip():
                merged[str(k).strip()] = str(v).strip()

    if explicit_keys:
        if not isinstance(explicit_keys, Mapping):
            raise ApprovalIntegrityError("approval_public_keys must be a mapping of {key_id: public_key}")
        for k, v in explicit_keys.items():
            ks = str(k).strip()
            vs = str(v).strip()
            if not ks or not vs:
                raise ApprovalIntegrityError("approval_public_keys entries must have non-empty key_id and key")
            merged[ks] = vs

    # Validate every configured public key upfront so bad config fails fast.
    for key_id, key_str in merged.items():
        if not key_id:
            raise ApprovalIntegrityError("approval_public_keys key_id must be non-empty")
        parse_ed25519_public_key(key_str)

    return merged


def _canonical_v2_value(field: str, receipt: Mapping[str, Any]) -> str:
    if field == "receipt_version":
        return str(int(receipt.get("receipt_version") or 2))
    if field == "override_acknowledged":
        return "true" if bool(receipt.get("override_acknowledged")) else "false"
    return str(receipt.get(field) or "")


def canonical_receipt_signing_bytes(receipt: Mapping[str, Any]) -> bytes:
    """Serialize signed receipt fields with domain separator matching backend."""
    missing = [f for f in SIGNED_RECEIPT_FIELDS if not receipt.get(f)]
    if missing:
        raise ApprovalIntegrityError(f"Approval receipt missing required signed fields: {missing}")

    version = int(receipt.get("receipt_version") or 1)
    if version >= 2:
        payload = {field: _canonical_v2_value(field, receipt) for field in SIGNED_RECEIPT_V2_FIELDS}
        raw_json = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return RECEIPT_V2_DOMAIN_SEPARATOR + raw_json

    payload = {field: str(receipt[field]) for field in SIGNED_RECEIPT_FIELDS}
    raw_json = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return RECEIPT_DOMAIN_SEPARATOR + raw_json


def verify_receipt_ed25519(
    receipt: Mapping[str, Any],
    public_keys: Mapping[str, str],
) -> tuple[str, str]:
    """Verify Ed25519 signature, algorithm, key_id, and signed payload bytes fail-closed."""
    if not isinstance(receipt, Mapping) or not receipt:
        raise ApprovalIntegrityError("Approved record is missing cryptographic receipt")

    alg = str(receipt.get("signature_algorithm") or "").strip()
    if alg != RECEIPT_SIGNATURE_ALGORITHM:
        raise ApprovalIntegrityError(
            f"Unsupported approval receipt signature_algorithm: {alg!r} (expected {RECEIPT_SIGNATURE_ALGORITHM!r})"
        )

    key_id = str(receipt.get("key_id") or "").strip()
    if not key_id:
        raise ApprovalIntegrityError("Approval receipt missing key_id")
    if key_id not in public_keys:
        raise ApprovalIntegrityError(f"Unknown approval signing key_id: {key_id!r}")

    sig_raw = str(receipt.get("signature") or "").strip()
    if not sig_raw:
        raise ApprovalIntegrityError("Approval receipt missing signature")

    try:
        sig_bytes = _decode_b64url(sig_raw)
    except Exception as exc:
        raise ApprovalIntegrityError(f"Malformed base64url approval signature: {exc}") from exc
    if len(sig_bytes) != 64:
        raise ApprovalIntegrityError("Invalid Ed25519 signature byte length")

    pub_key = parse_ed25519_public_key(public_keys[key_id])
    signing_bytes = canonical_receipt_signing_bytes(receipt)
    try:
        pub_key.verify(sig_bytes, signing_bytes)
    except InvalidSignature as exc:
        raise ApprovalIntegrityError("Invalid Ed25519 signature on approval receipt") from exc
    except Exception as exc:
        raise ApprovalIntegrityError(f"Approval receipt signature verification failed: {exc}") from exc

    return key_id, alg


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
    ttl_seconds: int = 900
    batch_id: Optional[str] = None
    approval_kind: str = "TOOL_APPROVAL"
    action_scope: str = "TOOL"
    policy_id: Optional[str] = None
    security_block_id: Optional[str] = None
    prompt_hash: Optional[str] = None
    execution_summary: Optional[str] = None

    @property
    def args_hash(self) -> str:
        return compute_args_hash(self.tool_name, self.args)

    @property
    def idempotency_key(self) -> str:
        return build_idempotency_key(self.execution_id, self.tool_call_id, self.args_hash)

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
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
            "approval_kind": self.approval_kind,
            "action_scope": self.action_scope,
        }
        if self.policy_id:
            payload["policy_id"] = self.policy_id
        if self.security_block_id:
            payload["security_block_id"] = self.security_block_id
        if self.prompt_hash:
            payload["prompt_hash"] = self.prompt_hash
        if self.execution_summary:
            payload["execution_summary"] = self.execution_summary
        return payload


@dataclass(slots=True)
class ApprovalGrant:
    """Verified approval grant bound strictly to one tool call and Ed25519 receipt."""

    approval_id: str
    execution_id: str
    project_id: str
    workspace_id: str
    session_id: str
    tool_call_id: str
    tool_name: str
    args_hash: str
    client_nonce: str
    decided_by: str
    decided_at: str
    expires_at: str
    key_id: str
    signature_algorithm: str
    receipt_signature: str
    receipt_version: int = 1
    approval_kind: str = "TOOL_APPROVAL"
    action_scope: str = "TOOL"
    policy_id: Optional[str] = None
    security_block_id: Optional[str] = None
    prompt_hash: Optional[str] = None
    decided_by_role: str = ""
    override_acknowledged: bool = False
    receipt: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_backend_record(
        cls,
        record: dict[str, Any],
        *,
        public_keys: Optional[Mapping[str, str]] = None,
        now: Optional[datetime] = None,
    ) -> "ApprovalGrant":
        receipt = record.get("receipt")
        if not isinstance(receipt, dict) or not receipt:
            raise ApprovalIntegrityError("Approved record is missing cryptographic receipt")

        keys = load_approval_public_keys(public_keys)
        if not keys:
            raise ApprovalIntegrityError(
                "No Ed25519 approval public keys configured; cannot verify approval receipt"
            )

        key_id, alg = verify_receipt_ed25519(receipt, keys)

        # Ensure receipt fields match envelope record fields when present on the record.
        for field_name in SIGNED_RECEIPT_FIELDS:
            if field_name in record and record[field_name] is not None:
                rec_val = str(record[field_name])
                rcp_val = str(receipt[field_name])
                if field_name == "args_hash":
                    rec_val = rec_val.lower()
                    rcp_val = rcp_val.lower()
                if field_name in ("decided_at", "expires_at"):
                    if _parse_iso_utc(rec_val) != _parse_iso_utc(rcp_val):
                        raise ApprovalIntegrityError(
                            f"Receipt '{field_name}' timestamp does not match approval record"
                        )
                elif rec_val != rcp_val:
                    raise ApprovalIntegrityError(
                        f"Receipt '{field_name}' does not match approval record"
                    )

        receipt_version = int(receipt.get("receipt_version") or 1)
        if receipt_version >= 2:
            for field_name in ("approval_kind", "action_scope"):
                if field_name in record and record[field_name] is not None:
                    if str(record[field_name]).strip().upper() != str(receipt.get(field_name) or "").strip().upper():
                        raise ApprovalIntegrityError(
                            f"Receipt v2 '{field_name}' does not match approval record"
                        )

        check_now = now or datetime.now(timezone.utc)
        try:
            exp_dt = _parse_iso_utc(str(receipt["expires_at"]))
            _parse_iso_utc(str(receipt["decided_at"]))
        except Exception as exc:
            raise ApprovalIntegrityError(f"Invalid receipt timestamp: {exc}") from exc
        if exp_dt <= check_now:
            raise ApprovalIntegrityError("Approval receipt has already expired")

        return cls(
            approval_id=str(receipt["approval_id"]),
            execution_id=str(receipt["execution_id"]),
            project_id=str(receipt["project_id"]),
            workspace_id=str(receipt["workspace_id"]),
            session_id=str(receipt["session_id"]),
            tool_call_id=str(receipt["tool_call_id"]),
            tool_name=str(receipt["tool_name"]),
            args_hash=str(receipt["args_hash"]).lower(),
            client_nonce=str(receipt["client_nonce"]),
            decided_by=str(receipt["decided_by"]),
            decided_at=str(receipt["decided_at"]),
            expires_at=str(receipt["expires_at"]),
            key_id=key_id,
            signature_algorithm=alg,
            receipt_signature=str(receipt["signature"]),
            receipt_version=receipt_version,
            approval_kind=str(receipt.get("approval_kind") or record.get("approval_kind") or "TOOL_APPROVAL").upper(),
            action_scope=str(receipt.get("action_scope") or record.get("action_scope") or "TOOL").upper(),
            policy_id=receipt.get("policy_id") or record.get("policy_id"),
            security_block_id=receipt.get("security_block_id") or record.get("security_block_id"),
            prompt_hash=receipt.get("prompt_hash") or record.get("prompt_hash"),
            decided_by_role=str(receipt.get("decided_by_role") or record.get("decided_by_role") or ""),
            override_acknowledged=bool(
                receipt.get("override_acknowledged")
                if "override_acknowledged" in receipt
                else record.get("override_acknowledged", False)
            ),
            receipt=dict(receipt),
        )

    def verify_against(
        self,
        tool_name: str,
        args: Optional[dict[str, Any]],
        *,
        execution_id: str,
        tool_call_id: str,
        expected_nonce: str,
        expected_session_id: Optional[str] = None,
        public_keys: Optional[Mapping[str, str]] = None,
        now: Optional[datetime] = None,
        expected_approval_kind: Optional[str] = None,
        expected_action_scope: Optional[str] = None,
        expected_prompt_hash: Optional[str] = None,
    ) -> None:
        """Fail closed if Ed25519 receipt signature, bindings, nonce, or expiry fail checks."""
        if not self.approval_id or not self.receipt_signature or not self.key_id:
            raise ApprovalIntegrityError("Approval receipt missing approval_id, key_id, or signature")
        if self.signature_algorithm != RECEIPT_SIGNATURE_ALGORITHM:
            raise ApprovalIntegrityError(
                f"Unsupported approval receipt signature_algorithm: {self.signature_algorithm!r}"
            )
        if public_keys is not None and self.receipt:
            verify_receipt_ed25519(self.receipt, load_approval_public_keys(public_keys))

        if self.tool_name != tool_name:
            raise ApprovalIntegrityError(
                f"Receipt tool mismatch: expected '{tool_name}', got '{self.tool_name}'"
            )
        expected_hash = compute_args_hash(tool_name, args)
        if not secrets.compare_digest(self.args_hash.lower(), expected_hash.lower()):
            raise ApprovalIntegrityError(
                f"Receipt args_hash mismatch for '{tool_name}': arguments changed after approval"
            )
        if self.execution_id != execution_id:
            raise ApprovalIntegrityError(
                f"Receipt execution_id mismatch: expected '{execution_id}', got '{self.execution_id}'"
            )
        if expected_session_id is not None and self.session_id != expected_session_id:
            raise ApprovalIntegrityError(
                f"Receipt session_id mismatch: expected '{expected_session_id}', got '{self.session_id}'"
            )
        if self.tool_call_id != tool_call_id:
            raise ApprovalIntegrityError(
                f"Receipt tool_call_id mismatch: expected '{tool_call_id}', got '{self.tool_call_id}'"
            )
        if not secrets.compare_digest(self.client_nonce, expected_nonce):
            raise ApprovalIntegrityError("Receipt client_nonce mismatch")
        if expected_approval_kind is not None:
            exp_kind = str(expected_approval_kind).strip().upper()
            got_kind = str(self.approval_kind or "TOOL_APPROVAL").strip().upper()
            if got_kind != exp_kind:
                raise ApprovalIntegrityError(
                    f"Receipt approval_kind mismatch: expected '{exp_kind}', got '{got_kind}'"
                )
        if expected_action_scope is not None:
            exp_scope = str(expected_action_scope).strip().upper()
            got_scope = str(self.action_scope or "TOOL").strip().upper()
            if got_scope != exp_scope:
                raise ApprovalIntegrityError(
                    f"Receipt action_scope mismatch: expected '{exp_scope}', got '{got_scope}'"
                )
        if expected_prompt_hash is not None:
            got_phash = str(self.prompt_hash or "")
            if not secrets.compare_digest(got_phash.lower(), str(expected_prompt_hash).lower()):
                raise ApprovalIntegrityError("Receipt prompt_hash mismatch")
        if not self.expires_at:
            raise ApprovalIntegrityError("Receipt missing expires_at timestamp")

        check_now = now or datetime.now(timezone.utc)
        try:
            exp_dt = _parse_iso_utc(self.expires_at)
        except Exception as exc:
            raise ApprovalIntegrityError(f"Invalid receipt expires_at timestamp: {exc}") from exc
        if exp_dt <= check_now:
            raise ApprovalIntegrityError("Approval receipt has already expired")
