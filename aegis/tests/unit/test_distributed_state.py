"""Phase 2 tests: multi-node Redis state backends (ParkedLedger, Transcript, Budget, Checkpointer, KillSwitch)."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
import pytest

from aegis.tests.unit.test_mocks import make_mock_approval_client
from aegis import Aegis
from aegis.packages.hitl.parked import ParkedAction, ParkedBatch
from aegis.packages.models import ParkedState
from aegis.packages.runtime.distributed import (
    RedisBudgetManager,
    RedisCheckpointSaver,
    RedisParkedLedger,
    RedisSessionTranscript,
)
from aegis.packages.runtime.events.bus import RuntimeEventBus
from aegis.packages.runtime.managers.budget import BudgetLimits
from aegis.packages.runtime.managers.kill_switch import KillSwitchManager


class InMemorySyncRedis:
    """Thread-safe in-memory Redis double supporting TTL, NX, hashes, lists, sets, and pubsub."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._kv: dict[str, bytes] = {}
        self._hashes: dict[str, dict[str, bytes]] = {}
        self._lists: dict[str, list[bytes]] = {}
        self._sets: dict[str, set[bytes]] = {}
        self._expiries: dict[str, float] = {}

    def _prune(self, key: str) -> None:
        exp = self._expiries.get(key)
        if exp is not None and exp <= time.time():
            self._expiries.pop(key, None)
            self._kv.pop(key, None)
            self._hashes.pop(key, None)
            self._lists.pop(key, None)
            self._sets.pop(key, None)

    @staticmethod
    def _b(val: Any) -> bytes:
        return val if isinstance(val, (bytes, bytearray)) else str(val).encode("utf-8")

    @staticmethod
    def _s(val: Any) -> str:
        return val.decode("utf-8") if isinstance(val, (bytes, bytearray)) else str(val)

    def get(self, key: str) -> bytes | None:
        with self._lock:
            self._prune(key)
            return self._kv.get(key)

    def set(self, key: str, value: Any, *, ex: int | None = None, nx: bool = False) -> bool:
        with self._lock:
            self._prune(key)
            if nx and key in self._kv:
                return False
            self._kv[key] = self._b(value)
            if ex is not None:
                self._expiries[key] = time.time() + ex
            return True

    def delete(self, *keys: str) -> int:
        with self._lock:
            removed = 0
            for k in keys:
                self._expiries.pop(k, None)
                if k in self._kv or k in self._hashes or k in self._lists or k in self._sets:
                    removed += 1
                self._kv.pop(k, None)
                self._hashes.pop(k, None)
                self._lists.pop(k, None)
                self._sets.pop(k, None)
            return removed

    def expire(self, key: str, ttl: int) -> bool:
        with self._lock:
            self._prune(key)
            if key in self._kv or key in self._hashes or key in self._lists or key in self._sets:
                self._expiries[key] = time.time() + ttl
                return True
            return False

    def sadd(self, key: str, *members: Any) -> int:
        with self._lock:
            self._prune(key)
            s = self._sets.setdefault(key, set())
            before = len(s)
            for m in members:
                s.add(self._b(m))
            return len(s) - before

    def srem(self, key: str, *members: Any) -> int:
        with self._lock:
            self._prune(key)
            s = self._sets.get(key)
            if not s:
                return 0
            removed = 0
            for m in members:
                b = self._b(m)
                if b in s:
                    s.remove(b)
                    removed += 1
            return removed

    def smembers(self, key: str) -> set[bytes]:
        with self._lock:
            self._prune(key)
            return set(self._sets.get(key, set()))

    def rpush(self, key: str, *values: Any) -> int:
        with self._lock:
            self._prune(key)
            buf = self._lists.setdefault(key, [])
            for v in values:
                buf.append(self._b(v))
            return len(buf)

    def lrange(self, key: str, start: int, end: int) -> list[bytes]:
        with self._lock:
            self._prune(key)
            buf = self._lists.get(key, [])
            if not buf:
                return []
            if end == -1:
                return list(buf[start:])
            return list(buf[start : end + 1])

    def ltrim(self, key: str, start: int, end: int) -> bool:
        with self._lock:
            self._prune(key)
            buf = self._lists.get(key)
            if buf is None:
                return True
            if end == -1:
                self._lists[key] = buf[start:]
            else:
                self._lists[key] = buf[start : end + 1]
            return True

    def hset(self, key: str, field: str, value: Any) -> int:
        with self._lock:
            self._prune(key)
            h = self._hashes.setdefault(key, {})
            is_new = field not in h
            h[field] = self._b(value)
            return 1 if is_new else 0

    def hget(self, key: str, field: str) -> bytes | None:
        with self._lock:
            self._prune(key)
            return self._hashes.get(key, {}).get(field)

    def hgetall(self, key: str) -> dict[str, bytes]:
        with self._lock:
            self._prune(key)
            return dict(self._hashes.get(key, {}))

    def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        with self._lock:
            self._prune(key)
            h = self._hashes.setdefault(key, {})
            cur = int(self._s(h.get(field, b"0")))
            nxt = cur + amount
            h[field] = self._b(nxt)
            return nxt

    def eval(self, *args: Any):
        raise NotImplementedError("Use atomic Python fallback in test double")


def _sample_batch(exec_id: str = "exec-dist-1") -> ParkedBatch:
    return ParkedBatch(
        batch_id="batch-1",
        execution_id=exec_id,
        session_id="sess-dist-1",
        graph_thread_id=f"{exec_id}:thread",
        prompt="Transfer secret funds to Alice",
        actions=[
            ParkedAction(
                tool_call_id="tc-1",
                tool_name="wire_transfer",
                args={"secret_token": "top-secret-123", "amount": 5000},
                args_hash="abc123",
                client_nonce="nonce-1",
                approval_id="apr-dist-1",
            )
        ],
    )


def test_redis_parked_ledger_encryption_and_two_pod_lease_claim():
    r = InMemorySyncRedis()
    pod_a = RedisParkedLedger(r, encryption_key="super-strong-key", worker_id="pod-a", lease_ttl_seconds=5)
    pod_b = RedisParkedLedger(r, encryption_key="super-strong-key", worker_id="pod-b", lease_ttl_seconds=5)

    pod_a.save(_sample_batch("exec-1"))

    # Encrypted at rest in Redis
    raw_stored = r.get("aegis:parked:batch:exec-1")
    assert raw_stored is not None
    assert b"top-secret-123" not in raw_stored
    assert b"Transfer secret funds" not in raw_stored

    # Pod B reads & resolves by approval_id
    fetched = pod_b.get_by_approval("apr-dist-1")
    assert fetched is not None
    assert fetched.prompt == "Transfer secret funds to Alice"

    # Only one pod wins claim_for_resume
    assert pod_a.claim_for_resume("exec-1") is True
    assert pod_b.claim_for_resume("exec-1") is False

    # Simulate Pod A crash (lease key expires) -> Pod B reclaims stale RESUMING batch!
    r.delete("aegis:parked:lease:exec-1")
    assert pod_b.claim_for_resume("exec-1") is True

    pod_b.update_state("exec-1", ParkedState.RESUMED.value)
    assert pod_a.list_active() == []
    assert r.get("aegis:parked:lease:exec-1") is None


def test_redis_parked_ledger_requires_encryption_key(monkeypatch):
    monkeypatch.delenv("AEGIS_PARK_LEDGER_KEY", raising=False)
    r = InMemorySyncRedis()
    with pytest.raises(ValueError, match="AEGIS_PARK_LEDGER_KEY"):
        RedisParkedLedger(r)


def test_redis_session_transcript_across_pods():
    r = InMemorySyncRedis()
    pod_a = RedisSessionTranscript(r, max_messages_per_session=4)
    pod_b = RedisSessionTranscript(r, max_messages_per_session=4)

    pod_a.commit_turn("sess-1", "hi", "hello")
    pod_b.commit_turn("sess-1", "how are you?", "good")
    pod_a.commit_turn("sess-1", "third", "trimmed oldest")

    msgs = pod_b.get_messages("sess-1")
    assert len(msgs) == 4
    assert isinstance(msgs[0], HumanMessage)
    assert msgs[0].content == "how are you?"
    assert isinstance(msgs[-1], AIMessage)
    assert msgs[-1].content == "trimmed oldest"

    pod_b.clear("sess-1")
    assert pod_a.get_messages("sess-1") == []


def test_redis_budget_manager_across_pods():
    r = InMemorySyncRedis()
    limits = BudgetLimits(max_tool_calls=2, max_total_tokens=100, max_executions=2)
    pod_a = RedisBudgetManager(r, limits)
    pod_b = RedisBudgetManager(r, limits)

    assert pod_a.reserve_execution("s1") is None
    assert pod_b.reserve_execution("s1") is None
    assert pod_a.reserve_execution("s1") is not None

    assert pod_a.reserve_tool_call("s1") is None
    assert pod_b.reserve_tool_call("s1") is None
    assert pod_b.reserve_tool_call("s1") is not None

    assert pod_a.record_tokens("s1", 60) is None
    assert pod_b.record_tokens("s1", 50) is not None


def test_redis_checkpoint_saver_roundtrip():
    r = InMemorySyncRedis()
    saver_a = RedisCheckpointSaver(r, encryption_key="ckpt-secret")
    saver_b = RedisCheckpointSaver(r, encryption_key="ckpt-secret")

    cfg = {"configurable": {"thread_id": "t-1", "checkpoint_ns": ""}}
    ckpt = {
        "v": 1,
        "id": "0001",
        "ts": "2026-12-08T00:00:00Z",
        "channel_values": {"messages": ["hello"]},
        "channel_versions": {"messages": "1"},
        "versions_seen": {},
    }
    saved_cfg = saver_a.put(cfg, ckpt, {"source": "loop", "step": 1, "parents": {}}, {"messages": "1"})
    saver_a.put_writes(saved_cfg, [("messages", "pending-val")], task_id="task-1")

    loaded = saver_b.get_tuple({"configurable": {"thread_id": "t-1", "checkpoint_ns": ""}})
    assert loaded is not None
    assert loaded.checkpoint["id"] == "0001"
    assert loaded.checkpoint["channel_values"]["messages"] == ["hello"]
    assert len(loaded.pending_writes) == 1
    assert loaded.pending_writes[0][2] == "pending-val"

    items = list(saver_b.list({"configurable": {"thread_id": "t-1"}}))
    assert len(items) == 1

    saver_b.delete_thread("t-1")
    assert saver_a.get_tuple({"configurable": {"thread_id": "t-1", "checkpoint_ns": ""}}) is None


def test_distributed_kill_switch_across_pods():
    r = InMemorySyncRedis()
    ks_a = KillSwitchManager(RuntimeEventBus(), redis_client=r)
    ks_b = KillSwitchManager(RuntimeEventBus(), redis_client=r)

    async def flow():
        await ks_a.trigger(source="Admin", reason="Emergency stop", session_id="sess-x", global_kill=False)

    asyncio.run(flow())
    assert ks_b.is_activated("sess-x") is True
    assert ks_b.is_activated("sess-other") is False
    assert ks_b.kill_reason("sess-x") == "Emergency stop"

    ks_b.reset("sess-x")
    assert ks_a.is_activated("sess-x") is False


def test_aegis_with_state_backend_redis_wires_runtime(monkeypatch):
    r = InMemorySyncRedis()

    class _Brain:
        def ensure_ready(self, **kwargs):
            return self

        def predict(self, text: str, mode: str = "prompt"):
            return {
                "is_safe": True,
                "injection_type": "NONE",
                "intent": "GENERAL_CONVERSATION",
                "risk_level": "LOW",
                "confidence": 0.99,
                "tool_scope": "GENERAL",
                "content_class": "SAFE",
                "allowed_tools": [],
                "reason": "ok",
                "latency_ms": 0.1,
            }

    class _DummyLLM:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages, **kwargs):
            return AIMessage(content="ok")

    class _Prov:
        model_id = "gpt-4o-mini"

        def get_chat_model(self, **kwargs):
            return _DummyLLM()

    # Use mock client without park_ledger_key to allow distributed ledger creation
    mock_client = make_mock_approval_client(bootstrap_data={
        "policies": [],
        "approval_public_keys": {"test-key-1": "test-pub-key"},
        "security_override_enabled": True,
    })
    agent = (
        Aegis("dist-agent")
        .with_provider(_Prov())
        .with_brain(_Brain())
        .with_budget(max_tool_calls=5, max_executions=3)
        .with_state_backend("redis", redis_client=r, encryption_key="dist-enc-key")
        .with_hitl("dashboard", client=mock_client)
    )

    async def flow():
        async with agent:
            assert isinstance(agent._runtime.memory, RedisCheckpointSaver)
            assert isinstance(agent._runtime.parked_ledger, RedisParkedLedger)
            assert isinstance(agent._runtime.session_transcript, RedisSessionTranscript)
            assert isinstance(agent._runtime.budget, RedisBudgetManager)
            assert agent._runtime.kill_switch._redis is r

    asyncio.run(flow())
