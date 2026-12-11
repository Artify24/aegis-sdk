"""Phase 2 tests: Concurrency, idempotency, effect ledger, leases, and 100+ parallel multi-tenant runs."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import threading

import pytest

from aegis.packages.config import AegisConfig
from aegis.packages.hitl.parked import ParkedBatch
from aegis.packages.hitl.pending_store import PendingHitlRecord
from aegis.packages.context import ExecutionContext
from aegis.packages.models import AgentRequest
from aegis.packages.runtime.kernel.kernel import RuntimeKernel
from aegis.packages.runtime.stores.effect_ledger import (
    EFFECT_COMPLETED,
    MongoEffectLedger,
    RedisEffectLedger,
)
from aegis.packages.runtime.stores.mongo_checkpointer import MongoCheckpointSaver
from aegis.packages.runtime.stores.mongo_parked_ledger import MongoParkedLedger
from aegis.packages.runtime.stores.mongo_pending_hitl import MongoPendingHitlStore
from aegis.packages.runtime.stores.mongo_transcript import MongoSessionTranscript
from aegis.packages.runtime.transcript import TranscriptEvent

from aegis.tests.unit.test_distributed_state import InMemorySyncRedis
from aegis.tests.unit.test_phase1_externalized_state import InMemoryMongoDatabase


def test_2b_effect_ledger_exactly_once_mongo_and_redis():
    db = InMemoryMongoDatabase()
    m_ledger = MongoEffectLedger(db["aegis_effect_ledger"])

    ok1, rec1 = m_ledger.try_begin("batch-1", "tc-1", owner="worker-a")
    assert ok1 is True and rec1 is not None
    # Concurrent worker cannot begin same (batch_id, tool_call_id)
    ok2, rec2 = m_ledger.try_begin("batch-1", "tc-1", owner="worker-b")
    assert ok2 is False and rec2 is not None

    m_ledger.mark_completed("batch-1", "tc-1", output="sent-ok")
    ok3, rec3 = m_ledger.try_begin("batch-1", "tc-1", owner="worker-b")
    assert ok3 is False
    assert rec3 is not None and rec3.status == EFFECT_COMPLETED and rec3.output == "sent-ok"

    # Redis EffectLedger
    r = InMemorySyncRedis()
    r_ledger = RedisEffectLedger(r)
    assert r_ledger.try_begin("batch-2", "tc-2", owner="pod-a")[0] is True
    assert r_ledger.try_begin("batch-2", "tc-2", owner="pod-b")[0] is False
    r_ledger.mark_completed("batch-2", "tc-2", output="done")
    ok_r, rec_r = r_ledger.try_begin("batch-2", "tc-2", owner="pod-b")
    assert ok_r is False and rec_r is not None and rec_r.output == "done"


def test_2c_lease_renewal_and_stale_lease_recovery():
    db = InMemoryMongoDatabase()
    col = db["aegis_parked_batches"]
    ledger_a = MongoParkedLedger(col, worker_id="worker-a", lease_ttl_seconds=10)
    ledger_b = MongoParkedLedger(col, worker_id="worker-b", lease_ttl_seconds=10)

    exp = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    ledger_a.save(
        ParkedBatch(
            batch_id="b-lease",
            execution_id="e-lease",
            session_id="s-lease",
            graph_thread_id="t-lease",
            expires_at=exp,
        )
    )
    assert ledger_a.claim_lease("e-lease", owner="worker-a", ttl_seconds=10) is True
    assert ledger_a.renew_lease("e-lease", owner="worker-a", ttl_seconds=20) is True
    assert ledger_b.renew_lease("e-lease", owner="worker-b", ttl_seconds=20) is False
    assert ledger_b.claim_lease("e-lease", owner="worker-b", ttl_seconds=10) is False

    # Simulate stale lease expiry
    col.update_one(
        {"execution_id": "e-lease"},
        {"$set": {"lease_until_dt": datetime.now(timezone.utc) - timedelta(seconds=5)}},
    )
    assert ledger_b.claim_lease("e-lease", owner="worker-b", ttl_seconds=10) is True


def test_2e_simultaneous_approve_deny_race_single_winner():
    db = InMemoryMongoDatabase()
    store = MongoPendingHitlStore(db["aegis_pending_hitl"])
    store.put(PendingHitlRecord(session_key="race-sess", session_id="race-sess"))

    winners: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(20)

    def _race(idx: int) -> None:
        barrier.wait()
        target = "APPROVED" if idx % 2 == 0 else "DENIED"
        res = store.update_status("race-sess", target, expected_status="PENDING")
        if res is not None:
            with lock:
                winners.append(res.status)

    threads = [threading.Thread(target=_race, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(winners) == 1
    assert winners[0] in ("APPROVED", "DENIED")


def test_2e_120_parallel_multi_tenant_runs_no_leakage():
    db = InMemoryMongoDatabase()
    t_a = MongoSessionTranscript(
        db["aegis_transcript_events"], workspace_id="ws-A", project_id="proj-A", agent_id="agent-1"
    )
    t_b = MongoSessionTranscript(
        db["aegis_transcript_events"], workspace_id="ws-B", project_id="proj-B", agent_id="agent-1"
    )
    ckpt_a = MongoCheckpointSaver(db, workspace_id="ws-A", project_id="proj-A", agent_id="agent-1")
    ckpt_b = MongoCheckpointSaver(db, workspace_id="ws-B", project_id="proj-B", agent_id="agent-1")

    async def _run_one(idx: int) -> None:
        is_a = idx % 2 == 0
        transcript = t_a if is_a else t_b
        ckpt = ckpt_a if is_a else ckpt_b
        tag = "A" if is_a else "B"
        sess_id = f"shared-sess-{(idx // 2) % 10}"
        transcript.append_event(
            TranscriptEvent(
                session_id=sess_id,
                execution_id=f"exec-{tag}-{idx}",
                role="human",
                content=f"secret-{tag}-{idx}",
            )
        )
        cfg = {"configurable": {"thread_id": sess_id, "checkpoint_ns": ""}}
        ckpt.put(
            cfg,
            {
                "v": 1,
                "id": f"ckpt-{tag}-{idx:04d}",
                "ts": "2026-12-09T00:00:00Z",
                "channel_values": {"tenant": tag},
                "channel_versions": {"tenant": "1"},
                "versions_seen": {},
            },
            {"source": "loop", "step": 1, "parents": {}},
            {"tenant": "1"},
        )

    async def _run_all() -> None:
        await asyncio.gather(*(_run_one(i) for i in range(120)))

    asyncio.run(_run_all())

    for s_idx in range(10):
        sess = f"shared-sess-{s_idx}"
        evs_a = t_a.load_by_session(sess)
        evs_b = t_b.load_by_session(sess)
        assert len(evs_a) == 6
        assert len(evs_b) == 6
        assert all("secret-A-" in e.content for e in evs_a)
        assert all("secret-B-" in e.content for e in evs_b)

        tup_a = ckpt_a.get_tuple({"configurable": {"thread_id": sess, "checkpoint_ns": ""}})
        tup_b = ckpt_b.get_tuple({"configurable": {"thread_id": sess, "checkpoint_ns": ""}})
        assert tup_a is not None and tup_a.checkpoint["channel_values"]["tenant"] == "A"
        assert tup_b is not None and tup_b.checkpoint["channel_values"]["tenant"] == "B"


def test_2d_prompt_size_limit_enforcement():
    cfg = AegisConfig(model="gpt-4o-mini", max_prompt_chars=20)
    kernel = RuntimeKernel(config=cfg)
    kernel.initialized = True
    ctx = ExecutionContext(
        request=AgentRequest(prompt="x" * 25),
    )
    with pytest.raises(ValueError, match="max_prompt_chars"):
        asyncio.run(kernel.execute(ctx))
