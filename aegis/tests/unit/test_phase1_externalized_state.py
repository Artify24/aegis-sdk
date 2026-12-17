"""Phase 1 tests: Externalized durable state (1B ParkedLedger, 1C PendingHITL, 1D Transcript+Outbox, 1A Checkpointer)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import threading
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
import pytest

from aegis.tests.unit.test_mocks import make_mock_approval_client
from aegis import Aegis
from aegis.packages.hitl.parked import ParkedAction, ParkedBatch
from aegis.packages.hitl.pending_store import PendingHitlRecord
from aegis.packages.models import ParkedState
from aegis.packages.observability.store import AegisCloudExecutionStore
from aegis.packages.runtime.distributed import (
    RedisPendingHitlStore,
    build_distributed_state_bundle,
    check_state_health,
)
from aegis.packages.runtime.parking import ResumeWorker
from aegis.packages.runtime.stores.mongo_checkpointer import (
    MongoCheckpointSaver,
    build_namespaced_thread_id,
)
from aegis.packages.runtime.stores.mongo_parked_ledger import MongoParkedLedger
from aegis.packages.runtime.stores.mongo_pending_hitl import MongoPendingHitlStore
from aegis.packages.runtime.stores.mongo_transcript import MongoSessionTranscript
from aegis.packages.runtime.stores.telemetry_outbox import (
    OUTBOX_DEAD_LETTER,
    OUTBOX_PENDING,
    OUTBOX_SENT,
    FileTelemetryOutboxStore,
    MongoTelemetryOutboxStore,
)
from aegis.packages.runtime.transcript import TranscriptEvent


# ---------------------------------------------------------------------------
# Thread-safe In-Memory PyMongo test double
# ---------------------------------------------------------------------------


def _match_condition(val: Any, cond: Any) -> bool:
    if isinstance(cond, dict):
        for op, target in cond.items():
            if op == "$ne":
                if val == target:
                    return False
            elif op == "$in":
                if isinstance(val, list):
                    if not any(v in target for v in val):
                        return False
                elif val not in target:
                    return False
            elif op == "$nin":
                if val in target:
                    return False
            elif op == "$lte":
                if val is None or val > target:
                    return False
            elif op == "$lt":
                if val is None or val >= target:
                    return False
            elif op == "$gt":
                if val is None or val <= target:
                    return False
            else:
                return False
        return True
    if isinstance(val, list):
        return cond in val or val == cond
    return val == cond


def _match_filter(doc: dict[str, Any], flt: dict[str, Any]) -> bool:
    for k, v in (flt or {}).items():
        if k == "$or":
            if not any(_match_filter(doc, sub) for sub in v):
                return False
        else:
            if not _match_condition(doc.get(k), v):
                return False
    return True


def _apply_update(doc: dict[str, Any], update: dict[str, Any], is_insert: bool = False) -> None:
    if "$set" in update:
        for k, v in update["$set"].items():
            doc[k] = v
    if is_insert and "$setOnInsert" in update:
        for k, v in update["$setOnInsert"].items():
            doc.setdefault(k, v)
    if "$inc" in update:
        for k, v in update["$inc"].items():
            doc[k] = (doc.get(k) or 0) + v


class _InMemoryCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, key: str, direction: int = 1) -> "_InMemoryCursor":
        self._docs.sort(key=lambda d: d.get(key) or "", reverse=(direction < 0))
        return self

    def limit(self, n: int) -> "_InMemoryCursor":
        self._docs = self._docs[:n]
        return self

    def __iter__(self):
        return iter(self._docs)


class InMemoryMongoCollection:
    def __init__(self, database: "InMemoryMongoDatabase", name: str) -> None:
        self.database = database
        self.name = name
        self._lock = threading.RLock()
        self._docs: list[dict[str, Any]] = []
        self._indexes: list[Any] = []

    def create_index(self, keys: Any, **kwargs: Any) -> str:
        self._indexes.append((keys, kwargs))
        return "idx"

    def find_one(self, flt: dict[str, Any] | None = None) -> dict[str, Any] | None:
        with self._lock:
            for d in self._docs:
                if _match_filter(d, flt or {}):
                    return dict(d)
            return None

    def find(self, flt: dict[str, Any] | None = None) -> _InMemoryCursor:
        with self._lock:
            matched = [dict(d) for d in self._docs if _match_filter(d, flt or {})]
            return _InMemoryCursor(matched)

    def insert_one(self, doc: dict[str, Any]) -> None:
        with self._lock:
            self._docs.append(dict(doc))

    def update_one(self, flt: dict[str, Any], update: dict[str, Any], upsert: bool = False) -> None:
        with self._lock:
            for d in self._docs:
                if _match_filter(d, flt):
                    _apply_update(d, update, is_insert=False)
                    return
            if upsert:
                new_doc = {k: v for k, v in flt.items() if not k.startswith("$") and not isinstance(v, dict)}
                _apply_update(new_doc, update, is_insert=True)
                self._docs.append(new_doc)

    def find_one_and_update(
        self,
        flt: dict[str, Any],
        update: dict[str, Any],
        return_document: bool = True,
    ) -> dict[str, Any] | None:
        with self._lock:
            for d in self._docs:
                if _match_filter(d, flt):
                    _apply_update(d, update, is_insert=False)
                    return dict(d)
            return None

    def delete_one(self, flt: dict[str, Any]) -> Any:
        class _Res:
            def __init__(self, count: int) -> None:
                self.deleted_count = count

        with self._lock:
            for idx, d in enumerate(self._docs):
                if _match_filter(d, flt):
                    self._docs.pop(idx)
                    return _Res(1)
            return _Res(0)

    def delete_many(self, flt: dict[str, Any]) -> Any:
        class _Res:
            def __init__(self, count: int) -> None:
                self.deleted_count = count

        with self._lock:
            before = len(self._docs)
            self._docs = [d for d in self._docs if not _match_filter(d, flt)]
            return _Res(before - len(self._docs))


class InMemoryMongoDatabase:
    def __init__(self) -> None:
        self._cols: dict[str, InMemoryMongoCollection] = {}

    def __getitem__(self, name: str) -> InMemoryMongoCollection:
        if name not in self._cols:
            self._cols[name] = InMemoryMongoCollection(self, name)
        return self._cols[name]

    def command(self, name: str) -> dict[str, Any]:
        return {"ok": 1}


# ---------------------------------------------------------------------------
# 1B: Parked Ledger Tests
# ---------------------------------------------------------------------------


def _sample_batch(exec_id: str = "exec-1", expires_delta_s: int = 300) -> ParkedBatch:
    exp = (datetime.now(timezone.utc) + timedelta(seconds=expires_delta_s)).isoformat()
    return ParkedBatch(
        batch_id=f"batch-{exec_id}",
        execution_id=exec_id,
        session_id="sess-1",
        graph_thread_id=f"thread-{exec_id}",
        workspace_id="ws-1",
        project_id="proj-1",
        agent_id="agent-1",
        prompt="send email",
        park_reason="requires approval",
        expires_at=exp,
        actions=[
            ParkedAction(
                tool_call_id="tc-1",
                tool_name="send_email",
                args={"to": "a@example.com"},
                args_hash="h1",
                client_nonce="n1",
                approval_id=f"apr-{exec_id}",
            )
        ],
    )


def test_1b_mongo_parked_ledger_restart_and_two_worker_lease_cas():
    db = InMemoryMongoDatabase()
    col = db["aegis_parked_batches"]

    # Process 1 saves batch (idempotent upsert)
    ledger_p1 = MongoParkedLedger(col, encryption_key="secret-key")
    batch = _sample_batch("exec-restart")
    ledger_p1.save(batch)
    ledger_p1.save(batch)  # idempotent upsert
    assert len(ledger_p1.list_all()) == 1

    # Simulate restart: new ledger instance reads from Mongo
    ledger_p2 = MongoParkedLedger(col, encryption_key="secret-key")
    loaded = ledger_p2.get("exec-restart")
    assert loaded is not None
    assert loaded.workspace_id == "ws-1"
    assert loaded.project_id == "proj-1"
    assert ledger_p2.get_by_approval("apr-exec-restart") is not None

    # Two workers race to claim lease -> only one succeeds
    worker_a = MongoParkedLedger(col, encryption_key="secret-key", worker_id="worker-a")
    worker_b = MongoParkedLedger(col, encryption_key="secret-key", worker_id="worker-b")
    assert worker_a.claim_lease("exec-restart", owner="worker-a", ttl_seconds=60) is True
    assert worker_b.claim_lease("exec-restart", owner="worker-b", ttl_seconds=60) is False

    # Mark resumed clears lease and transitions to RESUMED
    resumed = worker_a.mark_resumed("exec-restart", owner="worker-a")
    assert resumed is not None
    assert resumed.state == ParkedState.RESUMED.value
    assert worker_b.claim_lease("exec-restart", owner="worker-b") is False


def test_1b_mongo_parked_ledger_expiry_and_resume_worker():
    db = InMemoryMongoDatabase()
    ledger = MongoParkedLedger(db["aegis_parked_batches"])
    expired_batch = _sample_batch("exec-exp", expires_delta_s=-10)
    ledger.save(expired_batch)

    due = ledger.list_due()
    assert len(due) == 1

    worker = ResumeWorker(ledger=ledger)
    processed = asyncio.run(worker.tick())
    assert processed == 1
    after = ledger.get("exec-exp")
    assert after is not None
    assert after.state == ParkedState.EXPIRED.value


# ---------------------------------------------------------------------------
# 1C: Pending HITL State Tests
# ---------------------------------------------------------------------------


def test_1c_mongo_pending_hitl_cross_replica_cas_and_ttl():
    db = InMemoryMongoDatabase()
    col = db["aegis_pending_hitl"]

    replica_a = MongoPendingHitlStore(col, default_ttl_seconds=60)
    replica_b = MongoPendingHitlStore(col, default_ttl_seconds=60)

    rec = PendingHitlRecord(
        session_key="sess-hitl-1",
        session_id="sess-hitl-1",
        workspace_id="ws-1",
        project_id="proj-1",
        execution_id="exec-hitl-1",
        batch_id="batch-hitl-1",
        tool_call_ids=["tc-1"],
        approval_ids=["apr-1"],
        client_nonce="nonce-1",
        args_hash="hash-1",
        pending_prompt="delete prod db",
        pending_sig="sig-1",
    )
    replica_a.put(rec)

    # Replica B sees pending record after Replica A wrote it
    fetched = replica_b.get("sess-hitl-1")
    assert fetched is not None
    assert fetched.pending_sig == "sig-1"

    # Atomic CAS: PENDING -> APPROVED succeeds once, second transition fails
    approved = replica_b.update_status("sess-hitl-1", "APPROVED", expected_status="PENDING")
    assert approved is not None
    assert approved.status == "APPROVED"
    assert replica_a.update_status("sess-hitl-1", "DENIED", expected_status="PENDING") is None
    assert replica_a.get("sess-hitl-1") is None

    # Expired record is rejected and cleaned up
    exp_rec = PendingHitlRecord(
        session_key="sess-hitl-exp",
        session_id="sess-hitl-exp",
        expires_at=(datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
    )
    replica_a.put(exp_rec)
    assert replica_b.get("sess-hitl-exp") is None
    assert replica_b.cleanup_expired() >= 1


def test_1c_redis_pending_hitl_cas():
    from aegis.tests.unit.test_distributed_state import InMemorySyncRedis

    r = InMemorySyncRedis()
    store_a = RedisPendingHitlStore(r)
    store_b = RedisPendingHitlStore(r)
    store_a.put(PendingHitlRecord(session_key="s1", session_id="s1", pending_sig="abc"))
    assert store_b.get("s1") is not None
    assert store_b.update_status("s1", "APPROVED", expected_status="PENDING") is not None
    assert store_a.update_status("s1", "DENIED", expected_status="PENDING") is None


# ---------------------------------------------------------------------------
# 1D: Transcript + Telemetry Outbox Tests
# ---------------------------------------------------------------------------


def test_1d_mongo_transcript_monotonic_seq_and_restart():
    db = InMemoryMongoDatabase()
    col = db["aegis_transcript_events"]
    t1 = MongoSessionTranscript(col, workspace_id="ws-1", project_id="proj-1", agent_id="ag-1")
    t1.commit_turn("sess-t", "hello", "hi there", execution_id="exec-t1")

    # Simulate restart
    t2 = MongoSessionTranscript(col, workspace_id="ws-1", project_id="proj-1", agent_id="ag-1")
    t2.append_event(TranscriptEvent(session_id="sess-t", execution_id="exec-t2", role="human", content="next"))
    events = t2.load_by_session("sess-t")
    assert [e.seq for e in events] == [1, 2, 3]
    assert len(t2.load_by_execution("exec-t1")) == 2
    msgs = t2.get_messages("sess-t")
    assert isinstance(msgs[0], HumanMessage)
    assert isinstance(msgs[1], AIMessage)


def test_1d_telemetry_outbox_crash_recovery_and_dead_letter(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_TELEMETRY_ENABLED", "true")
    outbox_path = tmp_path / "outbox.json"
    store1 = AegisCloudExecutionStore(
        api_key="aegis_test_key",
        base_url="http://backend.local",
        outbox_path=str(outbox_path),
        max_retries=2,
    )
    # Enqueue as if execution completed, then process crashed before upload
    rec = store1.enqueue_report({"context": {"execution_id": "exec-crash-1"}, "status": "SUCCESS"})
    assert rec.status == OUTBOX_PENDING

    # Restarted process loads the same durable outbox file
    store2 = AegisCloudExecutionStore(
        api_key="aegis_test_key",
        base_url="http://backend.local",
        outbox_path=str(outbox_path),
        max_retries=2,
    )
    sent_calls: list[str] = []

    def _fake_send(payload: dict[str, Any], exec_id: str) -> tuple[bool, str | None]:
        sent_calls.append(exec_id)
        return True, None

    monkeypatch.setattr(store2, "_send_payload_sync", _fake_send)
    assert store2.flush_outbox() == 1
    assert sent_calls == ["exec-crash-1"]
    assert store2.outbox.get(rec.event_id).status == OUTBOX_SENT

    # Duplicate enqueue for already-sent event does not re-queue
    store2.enqueue_report({"context": {"execution_id": "exec-crash-1"}, "status": "SUCCESS"})
    assert store2.flush_outbox() == 0

    # Dead-letter after max_attempts
    db = InMemoryMongoDatabase()
    mongo_outbox = MongoTelemetryOutboxStore(db["aegis_telemetry_outbox"])
    store3 = AegisCloudExecutionStore(
        api_key="aegis_test_key",
        base_url="http://backend.local",
        outbox_store=mongo_outbox,
        max_retries=2,
    )
    bad_rec = store3.enqueue_report({"context": {"execution_id": "exec-fail-1"}, "status": "FAILED"})
    monkeypatch.setattr(store3, "_send_payload_sync", lambda p, e: (False, "503 unavailable"))
    assert store3.flush_outbox() == 0
    # Force next_retry_at due immediately for second attempt
    mongo_outbox._col.update_one(
        {"event_id": bad_rec.event_id},
        {"$set": {"next_retry_at_dt": datetime.now(timezone.utc) - timedelta(seconds=1)}},
    )
    assert store3.flush_outbox() == 0
    assert mongo_outbox.get(bad_rec.event_id).status == OUTBOX_DEAD_LETTER


# ---------------------------------------------------------------------------
# 1A: Mongo Checkpointer & Prod Guard & Health Check
# ---------------------------------------------------------------------------


def test_1a_mongo_checkpointer_roundtrip_namespacing_and_size_limit():
    db = InMemoryMongoDatabase()
    saver = MongoCheckpointSaver(
        db,
        workspace_id="ws-1",
        project_id="proj-1",
        agent_id="ag-1",
        max_checkpoint_bytes=4096,
        encryption_key="ckpt-key",
    )
    assert build_namespaced_thread_id("t1", workspace_id="ws-1", project_id="proj-1") == "ws-1:proj-1:_:_:t1"

    cfg = {"configurable": {"thread_id": "t-1", "checkpoint_ns": ""}}
    ckpt = {
        "v": 1,
        "id": "0001",
        "ts": "2026-12-09T00:00:00Z",
        "channel_values": {"messages": ["hello"]},
        "channel_versions": {"messages": "1"},
        "versions_seen": {},
    }
    saved_cfg = saver.put(cfg, ckpt, {"source": "loop", "step": 1, "parents": {}}, {"messages": "1"})
    saver.put_writes(saved_cfg, [("messages", "pending-val")], task_id="task-1")

    loaded = saver.get_tuple({"configurable": {"thread_id": "t-1", "checkpoint_ns": ""}})
    assert loaded is not None
    assert loaded.checkpoint["id"] == "0001"
    assert loaded.checkpoint["channel_values"]["messages"] == ["hello"]
    assert len(loaded.pending_writes) == 1

    # Size limit enforcement
    big_ckpt = {
        "v": 1,
        "id": "0002",
        "ts": "2026-12-09T00:00:01Z",
        "channel_values": {"messages": ["x" * 10000]},
        "channel_versions": {"messages": "2"},
        "versions_seen": {},
    }
    with pytest.raises(ValueError, match="max_checkpoint_bytes"):
        saver.put(cfg, big_ckpt, {"source": "loop", "step": 2, "parents": {}}, {"messages": "2"})

    saver.delete_thread("t-1")
    assert saver.get_tuple({"configurable": {"thread_id": "t-1", "checkpoint_ns": ""}}) is None


def test_prod_guard_and_aegis_mongo_wiring():
    with pytest.raises(ValueError, match="Production environment requires a durable state_backend"):
        build_distributed_state_bundle(backend="memory", environment="production")

    db = InMemoryMongoDatabase()
    bundle = build_distributed_state_bundle(
        backend="mongo",
        mongo_db=db,
        workspace_id="ws-1",
        project_id="proj-1",
        agent_id="ag-1",
        environment="production",
    )
    assert check_state_health(bundle)["ok"] is True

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
        Aegis("mongo-agent")
        .with_provider(_Prov())
        .with_brain(_Brain())
        .with_state_backend("mongo", mongo_db=db, encryption_key="mongo-enc-key", environment="production")
        .with_hitl("dashboard", client=mock_client)
    )

    async def flow():
        async with agent:
            assert isinstance(agent._runtime.memory, MongoCheckpointSaver)
            assert isinstance(agent._runtime.parked_ledger, MongoParkedLedger)
            assert isinstance(agent._runtime.pending_hitl_store, MongoPendingHitlStore)
            assert isinstance(agent._runtime.session_transcript, MongoSessionTranscript)
            health = agent._runtime.readyz()
            assert health["ok"] is True
            assert health["state_backend"] == "mongo"

    asyncio.run(flow())
