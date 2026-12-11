"""Distributed multi-node state backends (Redis / Postgres) for horizontal SDK scaling."""

from __future__ import annotations

import asyncio
import base64
from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from typing import Any, Iterator, Optional, Sequence
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    WRITES_IDX_MAP,
    get_checkpoint_id,
    get_checkpoint_metadata,
)

from ..hitl.parked import (
    ACTION_TERMINAL_STATES,
    PARKED_TERMINAL_STATES,
    ParkedAction,
    ParkedBatch,
    _utc_now_iso,
)
from ..models import ParkedState
from .managers.budget import BudgetLimits, SessionUsage

logger = logging.getLogger("aegis.runtime.distributed")


def create_sync_redis_client(url: str) -> Any:
    """Create a synchronous Redis client from *url* with safe timeouts."""
    try:
        import redis  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Distributed Redis state backend requires the 'redis' package. "
            "Install with: pip install aegis-security-sdk[distributed]"
        ) from exc

    return redis.Redis.from_url(
        url,
        decode_responses=False,
        socket_connect_timeout=5.0,
        socket_timeout=5.0,
    )


def _encode_str(val: str) -> bytes:
    return val.encode("utf-8")


def _decode_str(val: Any) -> str:
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8")
    return str(val)


def _derive_aes_key(raw_key: Optional[str]) -> Optional[bytes]:
    cleaned = str(raw_key or "").strip()
    if not cleaned:
        return None
    return hashlib.sha256(cleaned.encode("utf-8")).digest()


def _encrypt_bytes(aes_key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(aes_key).encrypt(nonce, plaintext, aad)
    return base64.b64encode(nonce + ct)


def _decrypt_bytes(aes_key: bytes, blob: bytes, aad: bytes) -> bytes:
    raw = base64.b64decode(blob)
    nonce, ct = raw[:12], raw[12:]
    return AESGCM(aes_key).decrypt(nonce, ct, aad)


# ---------------------------------------------------------------------------
# Distributed ParkedLedger (Redis + AES-GCM + atomic lease claim)
# ---------------------------------------------------------------------------


class RedisParkedLedger:
    """Redis-backed encrypted ParkedLedger with atomic distributed resume leases."""

    _AAD = b"aegis-redis-parked-v1"

    def __init__(
        self,
        redis_client: Any,
        *,
        encryption_key: Optional[str] = None,
        key_prefix: str = "aegis:parked",
        lease_ttl_seconds: int = 60,
        batch_ttl_seconds: int = 86400 * 7,
        worker_id: Optional[str] = None,
    ) -> None:
        raw_key = encryption_key if encryption_key is not None else os.getenv("AEGIS_PARK_LEDGER_KEY", "")
        aes_key = _derive_aes_key(raw_key)
        if aes_key is None:
            raise ValueError(
                "RedisParkedLedger requires AEGIS_PARK_LEDGER_KEY or an explicit encryption_key; "
                "refusing to store unencrypted prompts or tool arguments in shared Redis."
            )
        self._redis = redis_client
        self._aes_key = aes_key
        self._prefix = key_prefix.rstrip(":")
        self._lease_ttl = max(5, int(lease_ttl_seconds))
        self._batch_ttl = max(60, int(batch_ttl_seconds))
        self._worker_id = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
        self._local_lock = threading.RLock()

    def _batch_key(self, execution_id: str) -> str:
        return f"{self._prefix}:batch:{execution_id}"

    def _lease_key(self, execution_id: str) -> str:
        return f"{self._prefix}:lease:{execution_id}"

    def _approval_key(self, approval_id: str) -> str:
        return f"{self._prefix}:approval:{approval_id}"

    def _session_key(self, session_id: str) -> str:
        return f"{self._prefix}:session:{session_id}"

    def _active_set_key(self) -> str:
        return f"{self._prefix}:active"

    def _all_set_key(self) -> str:
        return f"{self._prefix}:all"

    def _serialize_batch(self, batch: ParkedBatch) -> bytes:
        raw = json.dumps(batch.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")
        return _encrypt_bytes(self._aes_key, raw, self._AAD)

    def _deserialize_batch(self, blob: Any) -> Optional[ParkedBatch]:
        if blob is None:
            return None
        raw_bytes = blob if isinstance(blob, (bytes, bytearray)) else str(blob).encode("utf-8")
        plaintext = _decrypt_bytes(self._aes_key, raw_bytes, self._AAD)
        return ParkedBatch.from_dict(json.loads(plaintext.decode("utf-8")))

    def _write_batch(self, batch: ParkedBatch) -> None:
        encoded = self._serialize_batch(batch)
        self._redis.set(self._batch_key(batch.execution_id), encoded, ex=self._batch_ttl)
        self._redis.sadd(self._all_set_key(), batch.execution_id)
        if batch.session_id:
            self._redis.sadd(self._session_key(batch.session_id), batch.execution_id)
            self._redis.expire(self._session_key(batch.session_id), self._batch_ttl)
        if batch.is_terminal():
            self._redis.srem(self._active_set_key(), batch.execution_id)
        else:
            self._redis.sadd(self._active_set_key(), batch.execution_id)
        for action in batch.actions:
            if action.approval_id:
                self._redis.set(
                    self._approval_key(action.approval_id),
                    _encode_str(batch.execution_id),
                    ex=self._batch_ttl,
                )
            for child_id in action.child_approval_ids:
                if child_id:
                    self._redis.set(
                        self._approval_key(child_id),
                        _encode_str(batch.execution_id),
                        ex=self._batch_ttl,
                    )

    def save(self, batch: ParkedBatch) -> ParkedBatch:
        with self._local_lock:
            self._write_batch(batch)
            return batch

    def get(self, execution_id: str) -> Optional[ParkedBatch]:
        blob = self._redis.get(self._batch_key(execution_id))
        return self._deserialize_batch(blob)

    def get_by_approval(self, approval_id: str) -> Optional[ParkedBatch]:
        exec_id = self._redis.get(self._approval_key(approval_id))
        if not exec_id:
            return None
        return self.get(_decode_str(exec_id))

    def list_active(self, session_id: Optional[str] = None) -> list[ParkedBatch]:
        raw_ids = (
            self._redis.smembers(self._session_key(session_id))
            if session_id is not None
            else self._redis.smembers(self._active_set_key())
        )
        out: list[ParkedBatch] = []
        for raw_id in raw_ids or ():
            batch = self.get(_decode_str(raw_id))
            if batch is None:
                continue
            if session_id is not None and batch.session_id != session_id:
                continue
            if not batch.is_terminal():
                out.append(batch)
        return out

    def list_all(self, session_id: Optional[str] = None) -> list[ParkedBatch]:
        raw_ids = (
            self._redis.smembers(self._session_key(session_id))
            if session_id is not None
            else self._redis.smembers(self._all_set_key())
        )
        out: list[ParkedBatch] = []
        for raw_id in raw_ids or ():
            batch = self.get(_decode_str(raw_id))
            if batch is not None:
                if session_id is None or batch.session_id == session_id:
                    out.append(batch)
        return out

    def update_state(
        self,
        execution_id: str,
        new_state: str,
        *,
        resume_error: Optional[str] = None,
    ) -> Optional[ParkedBatch]:
        with self._local_lock:
            batch = self.get(execution_id)
            if batch is None:
                return None
            if batch.is_terminal() and batch.state != new_state:
                return batch
            batch.state = new_state
            if resume_error is not None:
                batch.resume_error = resume_error
            if new_state in PARKED_TERMINAL_STATES and batch.resumed_at is None:
                batch.resumed_at = _utc_now_iso()
            self._write_batch(batch)
            if batch.is_terminal():
                self.release_resume_lease(execution_id)
            return batch

    def update_action(
        self,
        execution_id: str,
        tool_call_id: str,
        **updates: Any,
    ) -> Optional[ParkedAction]:
        with self._local_lock:
            batch = self.get(execution_id)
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
            self._write_batch(batch)
            return action

    def claim_for_resume(self, execution_id: str) -> bool:
        """Atomically claim a non-terminal batch using a TTL-backed distributed lease."""
        lease_acquired = bool(
            self._redis.set(
                self._lease_key(execution_id),
                _encode_str(self._worker_id),
                nx=True,
                ex=self._lease_ttl,
            )
        )
        if not lease_acquired:
            return False

        batch = self.get(execution_id)
        if batch is None or batch.is_terminal():
            self.release_resume_lease(execution_id)
            return False
        if batch.state == ParkedState.RESUMING.value:
            # Stale lease expired on a crashed worker -> reclaim cleanly!
            return True
        batch.state = ParkedState.RESUMING.value
        self._write_batch(batch)
        return True

    def renew_resume_lease(self, execution_id: str) -> bool:
        owner = self._redis.get(self._lease_key(execution_id))
        if owner is None or _decode_str(owner) != self._worker_id:
            return False
        return bool(self._redis.expire(self._lease_key(execution_id), self._lease_ttl))

    def release_resume_lease(self, execution_id: str) -> None:
        owner = self._redis.get(self._lease_key(execution_id))
        if owner is not None and _decode_str(owner) == self._worker_id:
            self._redis.delete(self._lease_key(execution_id))

    def claim_lease(
        self,
        execution_id: str,
        owner: Optional[str] = None,
        ttl_seconds: int = 60,
    ) -> bool:
        eff_owner = owner or self._worker_id
        eff_ttl = max(5, int(ttl_seconds))
        lease_acquired = bool(
            self._redis.set(
                self._lease_key(execution_id),
                _encode_str(eff_owner),
                nx=True,
                ex=eff_ttl,
            )
        )
        if not lease_acquired:
            return False
        batch = self.get(execution_id)
        if batch is None or batch.is_terminal():
            if _decode_str(self._redis.get(self._lease_key(execution_id)) or b"") == eff_owner:
                self._redis.delete(self._lease_key(execution_id))
            return False
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        batch.state = ParkedState.RESUMING.value
        batch.lease_owner = eff_owner
        batch.lease_until = (now + timedelta(seconds=eff_ttl)).isoformat()
        batch.resume_attempts = int(batch.resume_attempts or 0) + 1
        self._write_batch(batch)
        return True

    def release_lease(self, execution_id: str, owner: Optional[str] = None) -> None:
        if owner is None:
            self.release_resume_lease(execution_id)
            return
        cur = self._redis.get(self._lease_key(execution_id))
        if cur is not None and _decode_str(cur) == owner:
            self._redis.delete(self._lease_key(execution_id))

    def renew_lease(
        self,
        execution_id: str,
        owner: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
    ) -> bool:
        eff_owner = owner or self._worker_id
        eff_ttl = max(5, int(ttl_seconds if ttl_seconds is not None else self._lease_ttl))
        cur = self._redis.get(self._lease_key(execution_id))
        if cur is None or _decode_str(cur) != eff_owner:
            return False
        return bool(self._redis.expire(self._lease_key(execution_id), eff_ttl))

    def list_due(self, now: Optional[Any] = None, limit: int = 100) -> list[ParkedBatch]:
        from datetime import datetime, timezone
        from ..hitl.parked import _parse_iso_dt

        ref = now or datetime.now(timezone.utc)
        due: list[ParkedBatch] = []
        for batch in self.list_active():
            exp = _parse_iso_dt(batch.expires_at)
            if (exp is not None and exp <= ref) or batch.state in (
                ParkedState.PENDING.value,
                "PARTIALLY_APPROVED",
                "APPROVED",
            ):
                due.append(batch)
            if len(due) >= limit:
                break
        return due

    def mark_resumed(
        self, execution_id: str, owner: Optional[str] = None
    ) -> Optional[ParkedBatch]:
        res = self.update_state(execution_id, ParkedState.RESUMED.value)
        if res is not None:
            self.release_lease(execution_id, owner=owner)
        return res

    def mark_expired(
        self, execution_id: str, reason: Optional[str] = None
    ) -> Optional[ParkedBatch]:
        with self._local_lock:
            batch = self.get(execution_id)
            if batch is None:
                return None
            if batch.is_terminal():
                return batch
            for action in batch.actions:
                if action.state == "PENDING_APPROVAL":
                    action.state = "EXPIRED"
            batch.state = ParkedState.EXPIRED.value
            batch.resume_error = reason or "Parked approval batch expired before human decision."
            batch.resumed_at = batch.resumed_at or _utc_now_iso()
            batch.lease_owner = None
            batch.lease_until = None
            self._write_batch(batch)
            self.release_resume_lease(execution_id)
            return batch


# ---------------------------------------------------------------------------
# Distributed PendingHitlStore (Redis + TTL + atomic CAS)
# ---------------------------------------------------------------------------


class RedisPendingHitlStore:
    """Multi-node PendingHitlStore backed by Redis with TTL and atomic status transitions."""

    def __init__(
        self,
        redis_client: Any,
        *,
        key_prefix: str = "aegis:pending_hitl",
        default_ttl_seconds: int = 900,
    ) -> None:
        self._redis = redis_client
        self._prefix = key_prefix.rstrip(":")
        self._default_ttl = max(1, int(default_ttl_seconds))
        self._local_lock = threading.RLock()

    def _key(self, session_key: str) -> str:
        return f"{self._prefix}:{session_key}"

    def _active_key(self) -> str:
        return f"{self._prefix}:__active__"

    def put(self, record: Any) -> Any:
        from datetime import datetime, timedelta, timezone
        from ..hitl.parked import _parse_iso_dt, _utc_now_iso

        now = datetime.now(timezone.utc)
        exp_dt = _parse_iso_dt(record.expires_at)
        if exp_dt is None:
            exp_dt = now + timedelta(seconds=self._default_ttl)
            record.expires_at = exp_dt.isoformat()
        ttl = max(1, int((exp_dt - now).total_seconds()))
        record.updated_at = _utc_now_iso()
        payload = json.dumps(record.to_dict(), ensure_ascii=False, sort_keys=True)
        with self._local_lock:
            self._redis.set(self._key(record.session_key), _encode_str(payload), ex=ttl)
            if record.status == "PENDING":
                self._redis.sadd(self._active_key(), record.session_key)
            else:
                self._redis.srem(self._active_key(), record.session_key)
        return record

    def get(self, session_key: str) -> Any:
        from ..hitl.pending_store import PendingHitlRecord

        raw = self._redis.get(self._key(session_key))
        if not raw:
            self._redis.srem(self._active_key(), session_key)
            return None
        rec = PendingHitlRecord.from_dict(json.loads(_decode_str(raw)))
        if rec.status == "PENDING" and rec.is_expired():
            self.update_status(session_key, "EXPIRED", expected_status="PENDING")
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
    ) -> Any:
        from ..hitl.parked import _utc_now_iso
        from ..hitl.pending_store import PendingHitlRecord

        norm_new = str(new_status or "").strip().upper()
        norm_exp = str(expected_status or "PENDING").strip().upper()
        with self._local_lock:
            raw = self._redis.get(self._key(session_key))
            if not raw:
                return None
            rec = PendingHitlRecord.from_dict(json.loads(_decode_str(raw)))
            if rec.status != norm_exp:
                return None
            rec.status = norm_new
            rec.pending_approval = norm_new == "PENDING"
            rec.updated_at = _utc_now_iso()
            self.put(rec)
            return rec

    def delete(self, session_key: str) -> bool:
        with self._local_lock:
            self._redis.srem(self._active_key(), session_key)
            return bool(self._redis.delete(self._key(session_key)))

    def cleanup_expired(self, now: Optional[Any] = None) -> int:
        removed = 0
        for raw_key in self._redis.smembers(self._active_key()) or ():
            sk = _decode_str(raw_key)
            if self.get(sk) is None:
                removed += 1
        return removed

    def list_active(self) -> list[Any]:
        out: list[Any] = []
        for raw_key in self._redis.smembers(self._active_key()) or ():
            sk = _decode_str(raw_key)
            rec = self.get(sk)
            if rec is not None:
                out.append(rec)
        return out


# ---------------------------------------------------------------------------
# Distributed SessionTranscript (Redis List + TTL)
# ---------------------------------------------------------------------------


class RedisSessionTranscript:
    """Multi-node committed conversation transcript backed by Redis Lists."""

    def __init__(
        self,
        redis_client: Any,
        *,
        key_prefix: str = "aegis:transcript",
        max_messages_per_session: int = 100,
        session_ttl_seconds: int = 86400 * 7,
    ) -> None:
        self._redis = redis_client
        self._prefix = key_prefix.rstrip(":")
        self._max_messages = max(2, int(max_messages_per_session))
        self._ttl = max(60, int(session_ttl_seconds))

    def _key(self, session_id: str) -> str:
        return f"{self._prefix}:{session_id}"

    def _index_key(self) -> str:
        return f"{self._prefix}:__sessions__"

    def get_messages(self, session_id: str) -> list[BaseMessage]:
        raw_items = self._redis.lrange(self._key(session_id), 0, -1) or []
        out: list[BaseMessage] = []
        for item in raw_items:
            try:
                rec = json.loads(_decode_str(item))
                role = rec.get("role")
                content = rec.get("content", "")
                if role == "human":
                    out.append(HumanMessage(content=content))
                elif role == "ai":
                    out.append(AIMessage(content=content))
            except Exception:
                continue
        return out

    def commit_turn(self, session_id: str, prompt: str, response_text: Any) -> None:
        if not session_id or not prompt:
            return
        reply_str = "" if response_text is None else str(response_text)
        key = self._key(session_id)
        h_payload = json.dumps({"role": "human", "content": str(prompt)}).encode("utf-8")
        a_payload = json.dumps({"role": "ai", "content": reply_str}).encode("utf-8")
        self._redis.rpush(key, h_payload, a_payload)
        self._redis.ltrim(key, -self._max_messages, -1)
        self._redis.expire(key, self._ttl)
        self._redis.sadd(self._index_key(), session_id)

    def clear(self, session_id: str | None = None) -> None:
        if session_id is None:
            for sid in self._redis.smembers(self._index_key()) or ():
                self._redis.delete(self._key(_decode_str(sid)))
            self._redis.delete(self._index_key())
        else:
            self._redis.delete(self._key(session_id))
            self._redis.srem(self._index_key(), session_id)


# ---------------------------------------------------------------------------
# Distributed Atomic BudgetManager (Redis Lua + fallback)
# ---------------------------------------------------------------------------

_BUDGET_RESERVE_LUA = """
local key = KEYS[1]
local field = ARGV[1]
local amount = tonumber(ARGV[2])
local max_exec = tonumber(ARGV[3])
local max_tools = tonumber(ARGV[4])
local max_tokens = tonumber(ARGV[5])
local window_sec = tonumber(ARGV[6])
local now = tonumber(ARGV[7])

if window_sec > 0 then
    local ws = tonumber(redis.call('HGET', key, 'window_start') or '0')
    if ws == 0 or (now - ws) > window_sec then
        redis.call('DEL', key)
        redis.call('HSET', key, 'window_start', tostring(now))
    end
elseif redis.call('HEXISTS', key, 'window_start') == 0 then
    redis.call('HSET', key, 'window_start', tostring(now))
end

local execs = tonumber(redis.call('HGET', key, 'executions') or '0')
local tools = tonumber(redis.call('HGET', key, 'tool_calls') or '0')
local toks = tonumber(redis.call('HGET', key, 'total_tokens') or '0')

if field == 'executions' then
    execs = execs + amount
    if max_exec >= 0 and execs > max_exec then
        return {'ERR', 'executions', tostring(execs), tostring(max_exec)}
    end
    redis.call('HSET', key, 'executions', tostring(execs))
elseif field == 'tool_calls' then
    tools = tools + amount
    if max_tools >= 0 and tools > max_tools then
        return {'ERR', 'tool_calls', tostring(tools), tostring(max_tools)}
    end
    redis.call('HSET', key, 'tool_calls', tostring(tools))
elseif field == 'total_tokens' then
    toks = toks + amount
    if max_tokens >= 0 and toks > max_tokens then
        return {'ERR', 'total_tokens', tostring(toks), tostring(max_tokens)}
    end
    redis.call('HSET', key, 'total_tokens', tostring(toks))
end

redis.call('HSET', key, 'last_seen', tostring(now))
if window_sec > 0 then
    redis.call('EXPIRE', key, math.max(60, math.ceil(window_sec * 2)))
end
return {'OK'}
"""


class RedisBudgetManager:
    """Cluster-wide atomic session budget enforcement backed by Redis."""

    def __init__(
        self,
        redis_client: Any,
        limits: Optional[BudgetLimits] = None,
        *,
        key_prefix: str = "aegis:budget",
    ) -> None:
        self._redis = redis_client
        self.limits = limits or BudgetLimits()
        self._prefix = key_prefix.rstrip(":")
        self._lock = threading.RLock()

    def _key(self, session_id: str) -> str:
        return f"{self._prefix}:{session_id}"

    def _read_usage(self, session_id: str) -> SessionUsage:
        raw = self._redis.hgetall(self._key(session_id)) or {}
        decoded = {_decode_str(k): _decode_str(v) for k, v in raw.items()}
        now = time.time()
        ws = float(decoded.get("window_start") or now)
        if self.limits.window_seconds > 0 and (now - ws) > self.limits.window_seconds:
            self._redis.delete(self._key(session_id))
            return SessionUsage(window_start=now, last_seen=now)
        return SessionUsage(
            tool_calls=int(float(decoded.get("tool_calls") or 0)),
            total_tokens=int(float(decoded.get("total_tokens") or 0)),
            executions=int(float(decoded.get("executions") or 0)),
            window_start=ws,
            last_seen=float(decoded.get("last_seen") or now),
        )

    def violation_for(self, session_id: str) -> Optional[str]:
        limits = self.limits
        if limits.max_tool_calls is None and limits.max_total_tokens is None and limits.max_executions is None:
            return None
        u = self._read_usage(session_id)
        if limits.max_tool_calls is not None and u.tool_calls >= limits.max_tool_calls:
            return f"Session '{session_id}' exceeded max tool calls ({u.tool_calls}/{limits.max_tool_calls})."
        if limits.max_total_tokens is not None and u.total_tokens >= limits.max_total_tokens:
            return f"Session '{session_id}' exceeded token budget ({u.total_tokens}/{limits.max_total_tokens})."
        if limits.max_executions is not None and u.executions >= limits.max_executions:
            return f"Session '{session_id}' exceeded execution budget ({u.executions}/{limits.max_executions})."
        return None

    def _atomic_reserve(self, session_id: str, field_name: str, amount: int) -> Optional[str]:
        limits = self.limits
        if limits.max_tool_calls is None and limits.max_total_tokens is None and limits.max_executions is None:
            return None

        max_exec = -1 if limits.max_executions is None else int(limits.max_executions)
        max_tools = -1 if limits.max_tool_calls is None else int(limits.max_tool_calls)
        max_toks = -1 if limits.max_total_tokens is None else int(limits.max_total_tokens)
        now = time.time()

        if hasattr(self._redis, "eval"):
            try:
                res = self._redis.eval(
                    _BUDGET_RESERVE_LUA,
                    1,
                    self._key(session_id),
                    field_name,
                    str(amount),
                    str(max_exec),
                    str(max_tools),
                    str(max_toks),
                    str(float(limits.window_seconds or 0.0)),
                    str(now),
                )
                parts = [_decode_str(x) for x in res]
                if parts and parts[0] == "ERR":
                    dim, val, ceiling = parts[1], parts[2], parts[3]
                    if dim == "tool_calls":
                        return f"Session '{session_id}' exceeded max tool calls ({val}/{ceiling})."
                    if dim == "total_tokens":
                        return f"Session '{session_id}' exceeded token budget ({val}/{ceiling})."
                    return f"Session '{session_id}' exceeded execution budget ({val}/{ceiling})."
                return None
            except NotImplementedError:
                pass

        with self._lock:
            u = self._read_usage(session_id)
            if field_name == "executions":
                if limits.max_executions is not None and (u.executions + amount) > limits.max_executions:
                    return f"Session '{session_id}' exceeded execution budget ({u.executions + amount}/{limits.max_executions})."
                self._redis.hincrby(self._key(session_id), "executions", amount)
            elif field_name == "tool_calls":
                if limits.max_tool_calls is not None and (u.tool_calls + amount) > limits.max_tool_calls:
                    return f"Session '{session_id}' exceeded max tool calls ({u.tool_calls + amount}/{limits.max_tool_calls})."
                self._redis.hincrby(self._key(session_id), "tool_calls", amount)
            elif field_name == "total_tokens":
                if limits.max_total_tokens is not None and (u.total_tokens + amount) > limits.max_total_tokens:
                    return f"Session '{session_id}' exceeded token budget ({u.total_tokens + amount}/{limits.max_total_tokens})."
                self._redis.hincrby(self._key(session_id), "total_tokens", amount)
            self._redis.hset(self._key(session_id), "window_start", str(u.window_start))
            self._redis.hset(self._key(session_id), "last_seen", str(now))
            return None

    def reserve_execution(self, session_id: str) -> Optional[str]:
        return self._atomic_reserve(session_id, "executions", 1)

    def reserve_tool_call(self, session_id: str, count: int = 1) -> Optional[str]:
        return self._atomic_reserve(session_id, "tool_calls", max(0, int(count)))

    def record_tokens(self, session_id: str, tokens: int) -> Optional[str]:
        return self._atomic_reserve(session_id, "total_tokens", max(0, int(tokens)))

    def snapshot(self, session_id: str) -> SessionUsage:
        return self._read_usage(session_id)

    def reset(self, session_id: Optional[str] = None) -> None:
        if session_id is not None:
            self._redis.delete(self._key(session_id))


# ---------------------------------------------------------------------------
# Distributed LangGraph CheckpointSaver (Redis)
# ---------------------------------------------------------------------------


class RedisCheckpointSaver(BaseCheckpointSaver[str]):
    """LangGraph BaseCheckpointSaver backed by Redis (sync + async wrappers)."""

    _AAD = b"aegis-redis-checkpoint-v1"

    def __init__(
        self,
        redis_client: Any,
        *,
        key_prefix: str = "aegis:ckpt",
        ttl_seconds: int = 86400 * 7,
        encryption_key: Optional[str] = None,
    ) -> None:
        super().__init__()
        self._redis = redis_client
        self._prefix = key_prefix.rstrip(":")
        self._ttl = max(60, int(ttl_seconds))
        raw_key = encryption_key if encryption_key is not None else os.getenv("AEGIS_PARK_LEDGER_KEY", "")
        self._aes_key = _derive_aes_key(raw_key)

    def _protect(self, raw: bytes) -> bytes:
        if self._aes_key is None:
            return raw
        return _encrypt_bytes(self._aes_key, raw, self._AAD)

    def _unprotect(self, blob: Any) -> bytes:
        raw = blob if isinstance(blob, (bytes, bytearray)) else str(blob).encode("utf-8")
        if self._aes_key is None:
            return raw
        return _decrypt_bytes(self._aes_key, raw, self._AAD)

    def _ckpt_hash_key(self, thread_id: str, checkpoint_ns: str) -> str:
        return f"{self._prefix}:storage:{thread_id}:{checkpoint_ns}"

    def _blob_key(self, thread_id: str, checkpoint_ns: str, channel: str, version: Any) -> str:
        return f"{self._prefix}:blob:{thread_id}:{checkpoint_ns}:{channel}:{version}"

    def _writes_key(self, thread_id: str, checkpoint_ns: str, checkpoint_id: str) -> str:
        return f"{self._prefix}:writes:{thread_id}:{checkpoint_ns}:{checkpoint_id}"

    def _ns_set_key(self, thread_id: str) -> str:
        return f"{self._prefix}:nss:{thread_id}"

    def _load_blobs(
        self, thread_id: str, checkpoint_ns: str, versions: ChannelVersions
    ) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for k, v in versions.items():
            raw_blob = self._redis.get(self._blob_key(thread_id, checkpoint_ns, k, v))
            if not raw_blob:
                continue
            rec = json.loads(self._unprotect(raw_blob).decode("utf-8"))
            tag, b64_payload = rec["t"], rec["v"]
            if tag != "empty":
                values[k] = self.serde.loads_typed((tag, base64.b64decode(b64_payload)))
        return values

    def _load_writes(
        self, thread_id: str, checkpoint_ns: str, checkpoint_id: str
    ) -> list[tuple[str, str, Any]]:
        raw_map = self._redis.hgetall(self._writes_key(thread_id, checkpoint_ns, checkpoint_id)) or {}
        out: list[tuple[str, str, Any]] = []
        for _k, v_blob in raw_map.items():
            rec = json.loads(self._unprotect(v_blob).decode("utf-8"))
            val = self.serde.loads_typed((rec["t"], base64.b64decode(rec["v"])))
            out.append((rec["task_id"], rec["channel"], val))
        return out

    def _tuple_from_record(
        self, thread_id: str, checkpoint_ns: str, checkpoint_id: str, rec_blob: Any
    ) -> CheckpointTuple:
        rec = json.loads(self._unprotect(rec_blob).decode("utf-8"))
        checkpoint_: Checkpoint = self.serde.loads_typed(
            (rec["ckpt_t"], base64.b64decode(rec["ckpt_v"]))
        )
        metadata: CheckpointMetadata = self.serde.loads_typed(
            (rec["meta_t"], base64.b64decode(rec["meta_v"]))
        )
        parent_id = rec.get("parent_id")
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": checkpoint_id,
                }
            },
            checkpoint={
                **checkpoint_,
                "channel_values": self._load_blobs(
                    thread_id, checkpoint_ns, checkpoint_["channel_versions"]
                ),
            },
            metadata=metadata,
            pending_writes=self._load_writes(thread_id, checkpoint_ns, checkpoint_id),
            parent_config=(
                {
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": parent_id,
                    }
                }
                if parent_id
                else None
            ),
        )

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        c = checkpoint.copy()
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        values: dict[str, Any] = c.pop("channel_values")  # type: ignore[misc]

        for k, v in new_versions.items():
            if k in values:
                tag, raw_val = self.serde.dumps_typed(values[k])
            else:
                tag, raw_val = ("empty", b"")
            blob = json.dumps({
                "t": tag,
                "v": base64.b64encode(raw_val).decode("ascii"),
            }).encode("utf-8")
            self._redis.set(
                self._blob_key(thread_id, checkpoint_ns, k, v),
                self._protect(blob),
                ex=self._ttl,
            )

        ckpt_t, ckpt_v = self.serde.dumps_typed(c)
        meta_t, meta_v = self.serde.dumps_typed(get_checkpoint_metadata(config, metadata))
        rec_bytes = json.dumps({
            "ckpt_t": ckpt_t,
            "ckpt_v": base64.b64encode(ckpt_v).decode("ascii"),
            "meta_t": meta_t,
            "meta_v": base64.b64encode(meta_v).decode("ascii"),
            "parent_id": config["configurable"].get("checkpoint_id"),
        }).encode("utf-8")

        hkey = self._ckpt_hash_key(thread_id, checkpoint_ns)
        self._redis.hset(hkey, str(checkpoint["id"]), self._protect(rec_bytes))
        self._redis.expire(hkey, self._ttl)
        self._redis.sadd(self._ns_set_key(thread_id), checkpoint_ns)
        self._redis.expire(self._ns_set_key(thread_id), self._ttl)

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        checkpoint_id = str(config["configurable"]["checkpoint_id"])
        wkey = self._writes_key(thread_id, checkpoint_ns, checkpoint_id)
        existing = self._redis.hgetall(wkey) or {}
        existing_keys = {_decode_str(k) for k in existing.keys()}

        for idx, (channel, val) in enumerate(writes):
            mapped_idx = WRITES_IDX_MAP.get(channel, idx)
            inner_field = f"{task_id}:{mapped_idx}"
            if mapped_idx >= 0 and inner_field in existing_keys:
                continue
            t_tag, t_bytes = self.serde.dumps_typed(val)
            payload = json.dumps({
                "task_id": task_id,
                "channel": channel,
                "t": t_tag,
                "v": base64.b64encode(t_bytes).decode("ascii"),
                "task_path": task_path,
            }).encode("utf-8")
            self._redis.hset(wkey, inner_field, self._protect(payload))
        self._redis.expire(wkey, self._ttl)

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        hkey = self._ckpt_hash_key(thread_id, checkpoint_ns)
        ckpt_id = get_checkpoint_id(config)
        if ckpt_id:
            blob = self._redis.hget(hkey, ckpt_id)
            if not blob:
                return None
            return self._tuple_from_record(thread_id, checkpoint_ns, ckpt_id, blob)

        all_ckpts = self._redis.hgetall(hkey) or {}
        if not all_ckpts:
            return None
        latest_id = max(_decode_str(k) for k in all_ckpts.keys())
        raw_blob = all_ckpts.get(latest_id) or all_ckpts.get(_encode_str(latest_id))
        if not raw_blob:
            return None
        return self._tuple_from_record(thread_id, checkpoint_ns, latest_id, raw_blob)

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if config is None:
            return
        thread_id = str(config["configurable"]["thread_id"])
        ns_filter = config["configurable"].get("checkpoint_ns")
        namespaces = (
            [str(ns_filter)]
            if ns_filter is not None
            else [_decode_str(ns) for ns in (self._redis.smembers(self._ns_set_key(thread_id)) or ())]
        )
        before_id = get_checkpoint_id(before) if before else None
        count = 0
        for ns in namespaces:
            all_ckpts = self._redis.hgetall(self._ckpt_hash_key(thread_id, ns)) or {}
            for ckpt_id in sorted((_decode_str(k) for k in all_ckpts.keys()), reverse=True):
                if before_id and ckpt_id >= before_id:
                    continue
                raw_blob = all_ckpts.get(ckpt_id) or all_ckpts.get(_encode_str(ckpt_id))
                if not raw_blob:
                    continue
                tup = self._tuple_from_record(thread_id, ns, ckpt_id, raw_blob)
                if filter and not all((tup.metadata or {}).get(k) == v for k, v in filter.items()):
                    continue
                yield tup
                count += 1
                if limit is not None and count >= limit:
                    return

    def delete_thread(self, thread_id: str) -> None:
        namespaces = [_decode_str(ns) for ns in (self._redis.smembers(self._ns_set_key(thread_id)) or ())]
        for ns in namespaces:
            self._redis.delete(self._ckpt_hash_key(thread_id, ns))
        self._redis.delete(self._ns_set_key(thread_id))

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ):
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)


@dataclass(slots=True)
class DistributedStateBundle:
    """Resolved shared-state subsystem objects for multi-node RuntimeKernel."""

    backend: str
    checkpointer: Any = None
    parked_ledger: Any = None
    pending_hitl_store: Any = None
    session_transcript: Any = None
    telemetry_outbox: Any = None
    effect_ledger: Any = None
    budget_manager: Any = None
    redis_client: Any = None
    mongo_db: Any = None


def check_state_health(bundle: DistributedStateBundle) -> dict[str, Any]:
    """Run startup/readyz health check against the configured state backend."""
    backend = bundle.backend
    if backend in ("memory", "local", "inmemory"):
        return {"ok": True, "backend": "memory"}
    if backend == "redis" and bundle.redis_client is not None:
        try:
            ok = bool(bundle.redis_client.ping()) if hasattr(bundle.redis_client, "ping") else True
            return {"ok": ok, "backend": "redis"}
        except Exception as exc:
            return {"ok": False, "backend": "redis", "error": str(exc)}
    if backend == "mongo" and bundle.mongo_db is not None:
        try:
            if hasattr(bundle.mongo_db, "command"):
                bundle.mongo_db.command("ping")
            return {"ok": True, "backend": "mongo"}
        except Exception as exc:
            return {"ok": False, "backend": "mongo", "error": str(exc)}
    return {"ok": True, "backend": backend}


def build_distributed_state_bundle(
    *,
    backend: str,
    url: Optional[str] = None,
    redis_client: Any = None,
    mongo_db: Any = None,
    mongo_db_name: str = "aegis_runtime",
    encryption_key: Optional[str] = None,
    budget_limits: Optional[BudgetLimits] = None,
    lease_ttl_seconds: int = 60,
    session_ttl_seconds: int = 86400 * 7,
    checkpoint_max_bytes: int = 4 * 1024 * 1024,
    workspace_id: str = "",
    project_id: str = "",
    agent_id: str = "",
    environment: str = "development",
) -> DistributedStateBundle:
    """Build shared checkpointer, ledger, HITL, transcript, outbox, and budget instances."""
    norm = str(backend or "memory").strip().lower()
    norm_env = str(environment or "development").strip().lower()
    if norm in ("memory", "local", "inmemory"):
        if norm_env in ("prod", "production"):
            raise ValueError(
                "Production environment requires a durable state_backend ('mongo', 'redis', or 'postgres'), not 'memory'."
            )
        return DistributedStateBundle(backend="memory")

    if norm in ("mongo", "mongodb"):
        from .stores.mongo_parked_ledger import MongoParkedLedger, create_mongo_database
        from .stores.mongo_pending_hitl import MongoPendingHitlStore
        from .stores.mongo_transcript import MongoSessionTranscript
        from .stores.telemetry_outbox import MongoTelemetryOutboxStore
        from .stores.mongo_checkpointer import MongoCheckpointSaver
        from .stores.effect_ledger import MongoEffectLedger

        db = mongo_db
        if db is None:
            eff_url = (url or os.getenv("AEGIS_MONGO_URI") or os.getenv("AEGIS_STATE_URL") or "").strip()
            if not eff_url:
                raise ValueError("Distributed 'mongo' state backend requires a MongoDB URI or mongo_db.")
            db = create_mongo_database(eff_url, db_name=mongo_db_name)

        enc_key = encryption_key if encryption_key is not None else os.getenv("AEGIS_PARK_LEDGER_KEY", "")
        checkpointer = MongoCheckpointSaver(
            db,
            ttl_seconds=session_ttl_seconds,
            max_checkpoint_bytes=checkpoint_max_bytes,
            encryption_key=enc_key or None,
            workspace_id=workspace_id,
            project_id=project_id,
            agent_id=agent_id,
        )
        parked_ledger = MongoParkedLedger(
            db["aegis_parked_batches"],
            encryption_key=enc_key or None,
            lease_ttl_seconds=lease_ttl_seconds,
            batch_ttl_seconds=session_ttl_seconds,
        )
        pending_hitl_store = MongoPendingHitlStore(
            db["aegis_pending_hitl"],
            default_ttl_seconds=min(session_ttl_seconds, 900),
        )
        session_transcript = MongoSessionTranscript(
            db["aegis_transcript_events"],
            workspace_id=workspace_id,
            project_id=project_id,
            agent_id=agent_id,
            session_ttl_seconds=session_ttl_seconds,
        )
        telemetry_outbox = MongoTelemetryOutboxStore(
            db["aegis_telemetry_outbox"],
            sent_ttl_seconds=session_ttl_seconds,
        )
        effect_ledger = MongoEffectLedger(
            db["aegis_effect_ledger"],
            ttl_seconds=session_ttl_seconds,
        )
        return DistributedStateBundle(
            backend="mongo",
            checkpointer=checkpointer,
            parked_ledger=parked_ledger,
            pending_hitl_store=pending_hitl_store,
            session_transcript=session_transcript,
            telemetry_outbox=telemetry_outbox,
            effect_ledger=effect_ledger,
            mongo_db=db,
        )

    if norm == "redis":
        client = redis_client
        if client is None:
            if not url or not str(url).strip():
                raise ValueError("Distributed 'redis' state backend requires a Redis URL or redis_client.")
            client = create_sync_redis_client(str(url).strip())
        enc_key = encryption_key if encryption_key is not None else os.getenv("AEGIS_PARK_LEDGER_KEY", "")
        if not str(enc_key or "").strip():
            # Require explicit key in real distributed deployments so secrets are never plaintext in Redis.
            raise ValueError(
                "Distributed 'redis' state backend requires AEGIS_PARK_LEDGER_KEY or encryption_key."
            )
        checkpointer = RedisCheckpointSaver(
            client,
            ttl_seconds=session_ttl_seconds,
            encryption_key=enc_key,
        )
        parked_ledger = RedisParkedLedger(
            client,
            encryption_key=enc_key,
            lease_ttl_seconds=lease_ttl_seconds,
            batch_ttl_seconds=session_ttl_seconds,
        )
        pending_hitl_store = RedisPendingHitlStore(
            client,
            default_ttl_seconds=min(session_ttl_seconds, 900),
        )
        session_transcript = RedisSessionTranscript(
            client,
            session_ttl_seconds=session_ttl_seconds,
        )
        from .stores.effect_ledger import RedisEffectLedger

        effect_ledger = RedisEffectLedger(
            client,
            ttl_seconds=session_ttl_seconds,
        )
        budget_manager = (
            RedisBudgetManager(client, budget_limits) if budget_limits is not None else None
        )
        return DistributedStateBundle(
            backend="redis",
            checkpointer=checkpointer,
            parked_ledger=parked_ledger,
            pending_hitl_store=pending_hitl_store,
            session_transcript=session_transcript,
            effect_ledger=effect_ledger,
            budget_manager=budget_manager,
            redis_client=client,
        )

    if norm in ("postgres", "postgresql"):
        if not url or not str(url).strip():
            raise ValueError("Distributed 'postgres' state backend requires a PostgreSQL connection URL.")
        try:
            from langgraph.checkpoint.postgres import PostgresSaver  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL checkpointer requires 'langgraph-checkpoint-postgres' and 'psycopg'. "
                "Install with: pip install aegis-security-sdk[distributed]"
            ) from exc
        cm = PostgresSaver.from_conn_string(str(url).strip())
        saver = cm.__enter__()
        if hasattr(saver, "setup"):
            saver.setup()
        return DistributedStateBundle(backend="postgres", checkpointer=saver)

    raise ValueError(
        f"Unsupported Aegis state backend {backend!r}. Expected 'memory', 'mongo', 'redis', or 'postgres'."
    )
