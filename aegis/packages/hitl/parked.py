"""Ledger and data models for non-blocking parked HITL/policy/override batches."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import threading
from typing import Any, Optional, Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..models import ActionScope, ApprovalKind, BlockKind, ParkedState


PARKED_ACTIVE_STATES = frozenset({
    ParkedState.PENDING.value,
    "PARTIALLY_APPROVED",
    ParkedState.RESUMING.value,
    "APPROVED",
    "CHILD_PENDING",
    "EXECUTING",
})

PARKED_TERMINAL_STATES = frozenset({
    ParkedState.RESUMED.value,
    "COMPLETED",
    ParkedState.DENIED.value,
    ParkedState.EXPIRED.value,
    ParkedState.CANCELLED.value,
    ParkedState.RESUME_FAILED.value,
    "FAILED",
})

ACTION_TERMINAL_STATES = frozenset({
    "COMPLETED",
    "FAILED",
    "DENIED",
    "EXPIRED",
    "CANCELLED",
})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class ParkedAction:
    """Single staged tool call or prompt-gate waiting on a signed approval receipt."""

    tool_call_id: str
    tool_name: str
    args: dict[str, Any]
    args_hash: str
    client_nonce: str
    approval_id: str
    approval_kind: str = ApprovalKind.TOOL_APPROVAL.value
    action_scope: str = ActionScope.TOOL.value
    policy_id: Optional[str] = None
    security_block_id: Optional[str] = None
    prompt_hash: Optional[str] = None
    reason: str = ""
    policy_rules: list[str] = field(default_factory=list)
    state: str = "PENDING_APPROVAL"
    idempotency_key: str = ""
    grant: Optional[dict[str, Any]] = None
    output: Optional[str] = None
    error: Optional[str] = None
    child_approval_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "args": dict(self.args) if isinstance(self.args, dict) else {},
            "args_hash": self.args_hash,
            "client_nonce": self.client_nonce,
            "approval_id": self.approval_id,
            "approval_kind": self.approval_kind,
            "action_scope": self.action_scope,
            "policy_id": self.policy_id,
            "security_block_id": self.security_block_id,
            "prompt_hash": self.prompt_hash,
            "reason": self.reason,
            "policy_rules": list(self.policy_rules),
            "state": self.state,
            "idempotency_key": self.idempotency_key,
            "grant": dict(self.grant) if isinstance(self.grant, dict) else None,
            "output": self.output,
            "error": self.error,
            "child_approval_ids": list(self.child_approval_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ParkedAction":
        return cls(
            tool_call_id=str(data.get("tool_call_id") or ""),
            tool_name=str(data.get("tool_name") or ""),
            args=dict(data.get("args") or {}),
            args_hash=str(data.get("args_hash") or ""),
            client_nonce=str(data.get("client_nonce") or ""),
            approval_id=str(data.get("approval_id") or ""),
            approval_kind=str(data.get("approval_kind") or ApprovalKind.TOOL_APPROVAL.value),
            action_scope=str(data.get("action_scope") or ActionScope.TOOL.value),
            policy_id=data.get("policy_id"),
            security_block_id=data.get("security_block_id"),
            prompt_hash=data.get("prompt_hash"),
            reason=str(data.get("reason") or ""),
            policy_rules=list(data.get("policy_rules") or []),
            state=str(data.get("state") or "PENDING_APPROVAL"),
            idempotency_key=str(data.get("idempotency_key") or ""),
            grant=dict(data["grant"]) if isinstance(data.get("grant"), dict) else None,
            output=data.get("output"),
            error=data.get("error"),
            child_approval_ids=list(data.get("child_approval_ids") or []),
        )


@dataclass(slots=True)
class ParkedBatch:
    """Batch of parked approvals belonging to one isolated parked execution."""

    batch_id: str
    execution_id: str
    session_id: str
    graph_thread_id: str
    checkpoint_ns: str = ""
    prompt: str = ""
    block_kind: str = BlockKind.APPROVAL.value
    park_reason: str = ""
    parked_at: str = field(default_factory=_utc_now_iso)
    expires_at: str = ""
    state: str = ParkedState.PENDING.value
    actions: list[ParkedAction] = field(default_factory=list)
    layer1_context: dict[str, Any] = field(default_factory=dict)
    allowed_tools: list[str] = field(default_factory=list)
    caller_allowed_tools: Optional[list[str]] = None
    resume_error: Optional[str] = None
    user_id: Optional[str] = None
    aegis_mode: str = "enforce"
    resumed_at: Optional[str] = None

    def is_terminal(self) -> bool:
        return self.state in PARKED_TERMINAL_STATES

    def action_by_call_id(self, tool_call_id: str) -> Optional[ParkedAction]:
        for action in self.actions:
            if action.tool_call_id == tool_call_id:
                return action
        return None

    def action_by_approval_id(self, approval_id: str) -> Optional[ParkedAction]:
        for action in self.actions:
            if action.approval_id == approval_id:
                return action
        return None

    def to_summary(self) -> dict[str, Any]:
        """Return safe inspection metadata for Aegis.parked_requests / reports."""
        return {
            "batch_id": self.batch_id,
            "execution_id": self.execution_id,
            "session_id": self.session_id,
            "graph_thread_id": self.graph_thread_id,
            "block_kind": self.block_kind,
            "park_reason": self.park_reason,
            "parked_at": self.parked_at,
            "expires_at": self.expires_at,
            "state": self.state,
            "resume_error": self.resume_error,
            "approval_ids": [a.approval_id for a in self.actions if a.approval_id],
            "actions": [
                {
                    "tool_call_id": a.tool_call_id,
                    "tool_name": a.tool_name,
                    "approval_id": a.approval_id,
                    "approval_kind": a.approval_kind,
                    "action_scope": a.action_scope,
                    "policy_id": a.policy_id,
                    "security_block_id": a.security_block_id,
                    "state": a.state,
                }
                for a in self.actions
            ],
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "execution_id": self.execution_id,
            "session_id": self.session_id,
            "graph_thread_id": self.graph_thread_id,
            "checkpoint_ns": self.checkpoint_ns,
            "prompt": self.prompt,
            "block_kind": self.block_kind,
            "park_reason": self.park_reason,
            "parked_at": self.parked_at,
            "expires_at": self.expires_at,
            "state": self.state,
            "actions": [a.to_dict() for a in self.actions],
            "layer1_context": dict(self.layer1_context),
            "allowed_tools": list(self.allowed_tools),
            "caller_allowed_tools": list(self.caller_allowed_tools)
            if self.caller_allowed_tools is not None
            else None,
            "resume_error": self.resume_error,
            "user_id": self.user_id,
            "aegis_mode": self.aegis_mode,
            "resumed_at": self.resumed_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ParkedBatch":
        return cls(
            batch_id=str(data.get("batch_id") or ""),
            execution_id=str(data.get("execution_id") or ""),
            session_id=str(data.get("session_id") or ""),
            graph_thread_id=str(data.get("graph_thread_id") or ""),
            checkpoint_ns=str(data.get("checkpoint_ns") or ""),
            prompt=str(data.get("prompt") or ""),
            block_kind=str(data.get("block_kind") or BlockKind.APPROVAL.value),
            park_reason=str(data.get("park_reason") or ""),
            parked_at=str(data.get("parked_at") or _utc_now_iso()),
            expires_at=str(data.get("expires_at") or ""),
            state=str(data.get("state") or ParkedState.PENDING.value),
            actions=[ParkedAction.from_dict(a) for a in (data.get("actions") or [])],
            layer1_context=dict(data.get("layer1_context") or {}),
            allowed_tools=list(data.get("allowed_tools") or []),
            caller_allowed_tools=(
                list(data["caller_allowed_tools"])
                if data.get("caller_allowed_tools") is not None
                else None
            ),
            resume_error=data.get("resume_error"),
            user_id=data.get("user_id"),
            aegis_mode=str(data.get("aegis_mode") or "enforce"),
            resumed_at=data.get("resumed_at"),
        )


class ParkedLedger(Protocol):
    """Persistence contract for non-blocking parked execution batches."""

    def save(self, batch: ParkedBatch) -> ParkedBatch: ...
    def get(self, execution_id: str) -> Optional[ParkedBatch]: ...
    def get_by_approval(self, approval_id: str) -> Optional[ParkedBatch]: ...
    def list_active(self, session_id: Optional[str] = None) -> list[ParkedBatch]: ...
    def list_all(self, session_id: Optional[str] = None) -> list[ParkedBatch]: ...
    def update_state(
        self, execution_id: str, new_state: str, *, resume_error: Optional[str] = None
    ) -> Optional[ParkedBatch]: ...
    def update_action(
        self, execution_id: str, tool_call_id: str, **updates: Any
    ) -> Optional[ParkedAction]: ...
    def claim_for_resume(self, execution_id: str) -> bool: ...


class InMemoryParkedLedger:
    """Thread-safe in-memory ledger with atomic monotonic state transitions."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._batches: dict[str, ParkedBatch] = {}
        self._approval_index: dict[str, str] = {}

    def save(self, batch: ParkedBatch) -> ParkedBatch:
        with self._lock:
            self._batches[batch.execution_id] = batch
            for action in batch.actions:
                if action.approval_id:
                    self._approval_index[action.approval_id] = batch.execution_id
                for child_id in action.child_approval_ids:
                    if child_id:
                        self._approval_index[child_id] = batch.execution_id
            return batch

    def get(self, execution_id: str) -> Optional[ParkedBatch]:
        with self._lock:
            return self._batches.get(execution_id)

    def get_by_approval(self, approval_id: str) -> Optional[ParkedBatch]:
        with self._lock:
            execution_id = self._approval_index.get(approval_id)
            if not execution_id:
                return None
            return self._batches.get(execution_id)

    def list_active(self, session_id: Optional[str] = None) -> list[ParkedBatch]:
        with self._lock:
            out: list[ParkedBatch] = []
            for batch in self._batches.values():
                if session_id is not None and batch.session_id != session_id:
                    continue
                if not batch.is_terminal():
                    out.append(batch)
            return out

    def list_all(self, session_id: Optional[str] = None) -> list[ParkedBatch]:
        with self._lock:
            if session_id is None:
                return list(self._batches.values())
            return [b for b in self._batches.values() if b.session_id == session_id]

    def update_state(
        self,
        execution_id: str,
        new_state: str,
        *,
        resume_error: Optional[str] = None,
    ) -> Optional[ParkedBatch]:
        with self._lock:
            batch = self._batches.get(execution_id)
            if batch is None:
                return None
            if batch.is_terminal() and batch.state != new_state:
                return batch
            batch.state = new_state
            if resume_error is not None:
                batch.resume_error = resume_error
            if new_state in PARKED_TERMINAL_STATES and batch.resumed_at is None:
                batch.resumed_at = _utc_now_iso()
            return batch

    def update_action(
        self,
        execution_id: str,
        tool_call_id: str,
        **updates: Any,
    ) -> Optional[ParkedAction]:
        with self._lock:
            batch = self._batches.get(execution_id)
            if batch is None:
                return None
            action = batch.action_by_call_id(tool_call_id)
            if action is None:
                return None
            next_state = updates.get("state")
            if (
                action.state in ACTION_TERMINAL_STATES
                and next_state is not None
                and next_state != action.state
            ):
                return action
            for key, val in updates.items():
                if hasattr(action, key):
                    setattr(action, key, val)
            if action.approval_id:
                self._approval_index[action.approval_id] = batch.execution_id
            for child_id in action.child_approval_ids:
                if child_id:
                    self._approval_index[child_id] = batch.execution_id
            return action

    def claim_for_resume(self, execution_id: str) -> bool:
        with self._lock:
            batch = self._batches.get(execution_id)
            if batch is None or batch.is_terminal():
                return False
            if batch.state == ParkedState.RESUMING.value:
                return False
            batch.state = ParkedState.RESUMING.value
            return True


class FileParkedLedger(InMemoryParkedLedger):
    """Encrypted disk-backed parked ledger gated strictly by AEGIS_PARK_LEDGER_KEY."""

    def __init__(self, path: str | Path, encryption_key: Optional[str] = None) -> None:
        raw_key = encryption_key if encryption_key is not None else os.getenv("AEGIS_PARK_LEDGER_KEY", "")
        raw_key = str(raw_key or "").strip()
        if not raw_key:
            raise ValueError(
                "FileParkedLedger requires AEGIS_PARK_LEDGER_KEY or an explicit encryption_key; "
                "refusing to write unencrypted prompts or tool arguments to disk."
            )
        super().__init__()
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._aes_key = hashlib.sha256(raw_key.encode("utf-8")).digest()
        if self._path.exists():
            self._load_encrypted()

    def _encrypt_payload(self, payload: dict[str, Any]) -> bytes:
        nonce = secrets.token_bytes(12)
        aes = AESGCM(self._aes_key)
        plaintext = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ciphertext = aes.encrypt(nonce, plaintext, b"aegis-parked-ledger-v1")
        return base64.b64encode(nonce + ciphertext)

    def _decrypt_payload(self, blob: bytes) -> dict[str, Any]:
        raw = base64.b64decode(blob)
        nonce, ciphertext = raw[:12], raw[12:]
        aes = AESGCM(self._aes_key)
        plaintext = aes.decrypt(nonce, ciphertext, b"aegis-parked-ledger-v1")
        return json.loads(plaintext.decode("utf-8"))

    def _load_encrypted(self) -> None:
        raw_bytes = self._path.read_bytes().strip()
        if not raw_bytes:
            return
        data = self._decrypt_payload(raw_bytes)
        for item in data.get("batches", []):
            batch = ParkedBatch.from_dict(item)
            super().save(batch)

    def _flush_encrypted(self) -> None:
        with self._lock:
            payload = {"batches": [b.to_dict() for b in self._batches.values()]}
            encoded = self._encrypt_payload(payload)
            tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp_path.write_bytes(encoded)
            os.replace(tmp_path, self._path)

    def save(self, batch: ParkedBatch) -> ParkedBatch:
        saved = super().save(batch)
        self._flush_encrypted()
        return saved

    def update_state(
        self,
        execution_id: str,
        new_state: str,
        *,
        resume_error: Optional[str] = None,
    ) -> Optional[ParkedBatch]:
        updated = super().update_state(execution_id, new_state, resume_error=resume_error)
        self._flush_encrypted()
        return updated

    def update_action(
        self,
        execution_id: str,
        tool_call_id: str,
        **updates: Any,
    ) -> Optional[ParkedAction]:
        updated = super().update_action(execution_id, tool_call_id, **updates)
        self._flush_encrypted()
        return updated

    def claim_for_resume(self, execution_id: str) -> bool:
        claimed = super().claim_for_resume(execution_id)
        if claimed:
            self._flush_encrypted()
        return claimed
