"""Pending HITL state model, protocol, and in-memory store."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import threading
from typing import Any, Optional, Protocol

from .parked import _parse_iso_dt, _utc_now_iso

PENDING_HITL_TERMINAL_STATUSES = frozenset({"APPROVED", "DENIED", "EXPIRED", "CANCELLED"})


@dataclass(slots=True)
class PendingHitlRecord:
    """Durable pending HITL state keyed by session_key/session_id."""

    session_key: str
    session_id: str = ""
    workspace_id: str = ""
    project_id: str = ""
    agent_id: str = ""
    execution_id: str = ""
    batch_id: str = ""
    tool_call_ids: list[str] = field(default_factory=list)
    approval_ids: list[str] = field(default_factory=list)
    client_nonce: str = ""
    args_hash: str = ""
    pending_approval: bool = True
    pending_prompt: Optional[str] = None
    pending_sig: Optional[str] = None
    status: str = "PENDING"
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)
    expires_at: str = ""

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        exp = _parse_iso_dt(self.expires_at)
        if exp is None:
            return False
        return exp <= (now or datetime.now(timezone.utc))

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_key": self.session_key,
            "session_id": self.session_id,
            "workspace_id": self.workspace_id,
            "project_id": self.project_id,
            "agent_id": self.agent_id,
            "execution_id": self.execution_id,
            "batch_id": self.batch_id,
            "tool_call_ids": list(self.tool_call_ids),
            "approval_ids": list(self.approval_ids),
            "client_nonce": self.client_nonce,
            "args_hash": self.args_hash,
            "pending_approval": self.pending_approval,
            "pending_prompt": self.pending_prompt,
            "pending_sig": self.pending_sig,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "expires_at": self.expires_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PendingHitlRecord":
        return cls(
            session_key=str(data.get("session_key") or ""),
            session_id=str(data.get("session_id") or ""),
            workspace_id=str(data.get("workspace_id") or ""),
            project_id=str(data.get("project_id") or ""),
            agent_id=str(data.get("agent_id") or ""),
            execution_id=str(data.get("execution_id") or ""),
            batch_id=str(data.get("batch_id") or ""),
            tool_call_ids=list(data.get("tool_call_ids") or []),
            approval_ids=list(data.get("approval_ids") or []),
            client_nonce=str(data.get("client_nonce") or ""),
            args_hash=str(data.get("args_hash") or ""),
            pending_approval=bool(data.get("pending_approval", True)),
            pending_prompt=data.get("pending_prompt"),
            pending_sig=data.get("pending_sig"),
            status=str(data.get("status") or "PENDING"),
            created_at=str(data.get("created_at") or _utc_now_iso()),
            updated_at=str(data.get("updated_at") or _utc_now_iso()),
            expires_at=str(data.get("expires_at") or ""),
        )


class PendingHitlStore(Protocol):
    """Persistence contract for pending HITL approval state."""

    def put(self, record: PendingHitlRecord) -> PendingHitlRecord: ...
    def get(self, session_key: str) -> Optional[PendingHitlRecord]: ...
    def update_status(
        self,
        session_key: str,
        new_status: str,
        *,
        expected_status: str = "PENDING",
    ) -> Optional[PendingHitlRecord]: ...
    def delete(self, session_key: str) -> bool: ...
    def cleanup_expired(self, now: Optional[datetime] = None) -> int: ...
    def list_active(self) -> list[PendingHitlRecord]: ...


class InMemoryPendingHitlStore:
    """Thread-safe in-memory PendingHitlStore for dev/unit testing."""

    def __init__(self, default_ttl_seconds: int = 900) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, PendingHitlRecord] = {}
        self._default_ttl = max(1, int(default_ttl_seconds))

    def put(self, record: PendingHitlRecord) -> PendingHitlRecord:
        with self._lock:
            if not record.expires_at:
                record.expires_at = (
                    datetime.now(timezone.utc) + timedelta(seconds=self._default_ttl)
                ).isoformat()
            record.updated_at = _utc_now_iso()
            self._records[record.session_key] = record
            return record

    def get(self, session_key: str) -> Optional[PendingHitlRecord]:
        with self._lock:
            rec = self._records.get(session_key)
            if rec is None:
                return None
            if rec.status == "PENDING" and rec.is_expired():
                rec.status = "EXPIRED"
                rec.pending_approval = False
                rec.updated_at = _utc_now_iso()
                return None
            if rec.status != "PENDING":
                return None
            return rec

    def update_status(
        self,
        session_key: str,
        new_status: str,
        *,
        expected_status: str = "PENDING",
    ) -> Optional[PendingHitlRecord]:
        norm_new = str(new_status or "").strip().upper()
        norm_exp = str(expected_status or "PENDING").strip().upper()
        with self._lock:
            rec = self._records.get(session_key)
            if rec is None:
                return None
            if rec.status != norm_exp:
                return None
            rec.status = norm_new
            rec.pending_approval = norm_new == "PENDING"
            rec.updated_at = _utc_now_iso()
            return rec

    def delete(self, session_key: str) -> bool:
        with self._lock:
            return self._records.pop(session_key, None) is not None

    def cleanup_expired(self, now: Optional[datetime] = None) -> int:
        ref = now or datetime.now(timezone.utc)
        removed = 0
        with self._lock:
            for key in list(self._records.keys()):
                rec = self._records[key]
                if rec.is_expired(ref):
                    del self._records[key]
                    removed += 1
        return removed

    def list_active(self) -> list[PendingHitlRecord]:
        now = datetime.now(timezone.utc)
        with self._lock:
            return [
                r
                for r in self._records.values()
                if r.status == "PENDING" and not r.is_expired(now)
            ]
