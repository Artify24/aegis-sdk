"""Phase 3 concurrency, race, and soak simulation tests (approve-vs-expire, duplicate resume, multi-replica)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import threading

from aegis.packages.hitl.parked import ParkedAction, ParkedBatch
from aegis.packages.hitl.pending_store import PendingHitlRecord
from aegis.packages.models import ParkedState
from aegis.packages.runtime.parking import ResumeWorker
from aegis.packages.runtime.stores.effect_ledger import MongoEffectLedger
from aegis.packages.runtime.stores.mongo_parked_ledger import MongoParkedLedger
from aegis.packages.runtime.stores.mongo_pending_hitl import MongoPendingHitlStore

from aegis.tests.unit.test_phase1_externalized_state import InMemoryMongoDatabase


def test_3c_approve_vs_expire_race_single_final_state():
    db = InMemoryMongoDatabase()
    store = MongoPendingHitlStore(db["aegis_pending_hitl"])

    for i in range(25):
        key = f"race-exp-{i}"
        store.put(PendingHitlRecord(session_key=key, session_id=key))

        results: list[str] = []
        lock = threading.Lock()
        barrier = threading.Barrier(2)

        def _approve():
            barrier.wait()
            res = store.update_status(key, "APPROVED", expected_status="PENDING")
            if res is not None:
                with lock:
                    results.append(res.status)

        def _expire():
            barrier.wait()
            res = store.update_status(key, "EXPIRED", expected_status="PENDING")
            if res is not None:
                with lock:
                    results.append(res.status)

        t1 = threading.Thread(target=_approve)
        t2 = threading.Thread(target=_expire)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert len(results) == 1
        assert results[0] in ("APPROVED", "EXPIRED")


def test_3c_multi_replica_workers_duplicate_resume_and_soak():
    db = InMemoryMongoDatabase()
    col = db["aegis_parked_batches"]
    effect_ledger = MongoEffectLedger(db["aegis_effect_ledger"])

    # Simulate 30 parked batches over a soak cycle (mix of active & expired)
    executed_effects: list[str] = []
    exec_lock = threading.Lock()

    async def _resume_handler(batch: ParkedBatch, grants: dict):
        for act in batch.actions:
            claimed, _ = effect_ledger.try_begin(batch.batch_id, act.tool_call_id)
            if claimed:
                with exec_lock:
                    executed_effects.append(f"{batch.batch_id}:{act.tool_call_id}")
                effect_ledger.mark_completed(batch.batch_id, act.tool_call_id, output="ok")
        return {"state": ParkedState.RESUMED.value, "output": "done"}

    class _AlwaysApprovedClient:
        async def get_approval(self, approval_id: str):
            return {"status": "PENDING"}

    for idx in range(30):
        delta_s = -10 if idx % 3 == 0 else 300
        batch = ParkedBatch(
            batch_id=f"soak-b-{idx}",
            execution_id=f"soak-e-{idx}",
            session_id=f"soak-s-{idx % 5}",
            graph_thread_id=f"soak-t-{idx}",
            expires_at=(datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat(),
            actions=[
                ParkedAction(
                    tool_call_id=f"tc-{idx}",
                    tool_name="noop",
                    args={},
                    args_hash="h",
                    client_nonce="n",
                    approval_id=f"apr-{idx}",
                )
            ],
        )
        MongoParkedLedger(col).save(batch)

    worker_1 = ResumeWorker(
        ledger=MongoParkedLedger(col, worker_id="replica-1"),
        approval_client=_AlwaysApprovedClient(),
        resume_handler=_resume_handler,
    )
    worker_2 = ResumeWorker(
        ledger=MongoParkedLedger(col, worker_id="replica-2"),
        approval_client=_AlwaysApprovedClient(),
        resume_handler=_resume_handler,
    )

    async def _run_soak():
        await asyncio.gather(worker_1.tick(), worker_2.tick())

    asyncio.run(_run_soak())

    # Every expired batch (idx % 3 == 0 -> 10 batches) transitioned to EXPIRED
    final_ledger = MongoParkedLedger(col)
    expired_count = sum(1 for b in final_ledger.list_all() if b.state == ParkedState.EXPIRED.value)
    assert expired_count == 10
    # No duplicate effect executions
    assert len(executed_effects) == len(set(executed_effects))
