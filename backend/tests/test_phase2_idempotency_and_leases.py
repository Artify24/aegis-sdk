"""Phase 2 backend tests: Idempotency records, leader lease, and max body size middleware."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from app.middleware.rate_limit import MaxBodySizeMiddleware
from app.services.idempotency_service import (
    compute_request_hash,
    get_idempotent_response,
    record_idempotent_response,
)
from app.services.redis_service import acquire_leader_lease, release_leader_lease


class _AsyncInMemoryCollection:
    def __init__(self) -> None:
        self.docs: list[dict] = []

    async def find_one(self, flt: dict):
        for d in self.docs:
            if all(d.get(k) == v for k, v in flt.items() if not k.startswith("$")):
                return dict(d)
        return None

    async def update_one(self, flt: dict, update: dict, upsert: bool = False):
        for d in self.docs:
            if all(d.get(k) == v for k, v in flt.items()):
                if "$set" in update:
                    d.update(update["$set"])
                return
        if upsert:
            doc = dict(flt)
            if "$setOnInsert" in update:
                doc.update(update["$setOnInsert"])
            if "$set" in update:
                doc.update(update["$set"])
            self.docs.append(doc)

    async def find_one_and_update(self, flt: dict, update: dict, upsert: bool = False, return_document=None):
        now_match = None
        for d in self.docs:
            if d.get("lock_name") == flt.get("lock_name"):
                now_match = d
                break
        if now_match is not None:
            # Check $or condition
            or_conds = flt.get("$or") or []
            allowed = False
            for c in or_conds:
                if "owner_id" in c and now_match.get("owner_id") == c["owner_id"]:
                    allowed = True
                if "expires_at" in c and now_match.get("expires_at") <= c["expires_at"]["$lte"]:
                    allowed = True
            if not allowed:
                return None
            now_match.update(update.get("$set", {}))
            return dict(now_match)
        if upsert:
            doc = dict(update.get("$set", {}))
            self.docs.append(doc)
            return dict(doc)
        return None

    async def delete_one(self, flt: dict):
        self.docs = [d for d in self.docs if not all(d.get(k) == v for k, v in flt.items())]


class _AsyncDummyDB:
    def __init__(self) -> None:
        self.idempotency_records = _AsyncInMemoryCollection()
        self.leader_locks = _AsyncInMemoryCollection()


def test_idempotency_service_replay_and_conflict():
    db = _AsyncDummyDB()
    req_hash = compute_request_hash({"a": 1})

    async def flow():
        assert await get_idempotent_response(
            db, scope_id="proj-1", resource="execution_ingest", idempotency_key="k1", request_hash=req_hash
        ) is None
        await record_idempotent_response(
            db,
            scope_id="proj-1",
            resource="execution_ingest",
            idempotency_key="k1",
            request_hash=req_hash,
            response_body={"execution_id": "e1"},
        )
        cached = await get_idempotent_response(
            db, scope_id="proj-1", resource="execution_ingest", idempotency_key="k1", request_hash=req_hash
        )
        assert cached == {"execution_id": "e1"}

        with pytest.raises(HTTPException) as exc:
            await get_idempotent_response(
                db,
                scope_id="proj-1",
                resource="execution_ingest",
                idempotency_key="k1",
                request_hash=compute_request_hash({"a": 2}),
            )
        assert exc.value.status_code == 409

    asyncio.run(flow())


def test_leader_lease_mongo_fallback_single_leader():
    db = _AsyncDummyDB()

    async def flow():
        assert await acquire_leader_lease("sweeper", "pod-a", ttl_seconds=30, db=db) is True
        assert await acquire_leader_lease("sweeper", "pod-b", ttl_seconds=30, db=db) is False
        # Renew by owner works
        assert await acquire_leader_lease("sweeper", "pod-a", ttl_seconds=30, db=db) is True
        await release_leader_lease("sweeper", "pod-a", db=db)
        assert await acquire_leader_lease("sweeper", "pod-b", ttl_seconds=30, db=db) is True

    asyncio.run(flow())


def test_max_body_size_middleware_rejects_oversized():
    app = FastAPI()
    app.add_middleware(MaxBodySizeMiddleware, max_bytes=1024)

    @app.post("/ingest")
    async def ingest(body: dict):
        return {"ok": True}

    client = TestClient(app)
    res_ok = client.post("/ingest", json={"small": "ok"})
    assert res_ok.status_code == 200

    res_big = client.post("/ingest", json={"big": "x" * 2048})
    assert res_big.status_code == 413
