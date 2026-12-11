"""Phase 3 backend hardening tests: API key lifecycle, bootstrap scoping, ingest dedupe, and /readyz."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.database import setup_indexes
from app.main import app
from app.services.sdk_auth_service import hash_api_key


def test_3b_sdk_api_key_lifecycle_and_bootstrap_scoping(fake_db):
    now = datetime.now(timezone.utc)

    async def _seed():
        await setup_indexes()
        await fake_db.workspaces.insert_one({"workspace_id": "ws-1", "name": "WS", "slug": "ws"})
        await fake_db.projects.insert_one(
            {"_id": "proj-active", "workspace_id": "ws-1", "name": "Active", "is_active": True}
        )
        await fake_db.projects.insert_one(
            {"_id": "proj-inactive", "workspace_id": "ws-1", "name": "Inactive", "is_active": False}
        )
        await fake_db.policies.insert_one(
            {"_id": "pol-1", "workspace_id": "ws-1", "project_id": "proj-active", "name": "P1", "rules": []}
        )
        await fake_db.policies.insert_one(
            {"_id": "pol-other", "workspace_id": "ws-2", "project_id": "proj-other", "name": "P2", "rules": []}
        )
        for key_id, raw_key, proj_id, active, exp in [
            ("k-valid", "aegis_valid_key", "proj-active", True, now + timedelta(days=1)),
            ("k-disabled", "aegis_disabled_key", "proj-active", False, now + timedelta(days=1)),
            ("k-expired", "aegis_expired_key", "proj-active", True, now - timedelta(minutes=5)),
            ("k-inactive-proj", "aegis_inactive_proj_key", "proj-inactive", True, now + timedelta(days=1)),
        ]:
            await fake_db.api_keys.insert_one(
                {
                    "key_id": key_id,
                    "key_hash": hash_api_key(raw_key),
                    "project_id": proj_id,
                    "workspace_id": "ws-1",
                    "is_active": active,
                    "expires_at": exp,
                }
            )

    asyncio.run(_seed())
    client = TestClient(app)

    assert client.post("/api/sdk/auth").status_code == 401
    assert client.post("/api/sdk/auth", headers={"Authorization": "Bearer wrong"}).status_code == 401

    r_dis = client.post("/api/sdk/auth", headers={"Authorization": "Bearer aegis_disabled_key"})
    assert r_dis.status_code == 401 and r_dis.json()["detail"]["error"] == "KEY_DISABLED"

    r_exp = client.post("/api/sdk/auth", headers={"Authorization": "Bearer aegis_expired_key"})
    assert r_exp.status_code == 401 and r_exp.json()["detail"]["error"] == "KEY_EXPIRED"

    r_inact = client.post("/api/sdk/auth", headers={"Authorization": "Bearer aegis_inactive_proj_key"})
    assert r_inact.status_code == 401 and r_inact.json()["detail"]["error"] == "PROJECT_NOT_FOUND_OR_INACTIVE"

    r_ok = client.post("/api/sdk/auth", headers={"Authorization": "Bearer aegis_valid_key"})
    assert r_ok.status_code == 200
    sdk_token = r_ok.json()["sdk_token"]

    r_boot = client.get("/api/sdk/bootstrap", headers={"Authorization": f"Bearer {sdk_token}"})
    assert r_boot.status_code == 200
    assert r_boot.json()["project_id"] == "proj-active"


def test_3b_execution_ingest_idempotency_dedupe(fake_db):
    async def _seed():
        await setup_indexes()
        await fake_db.workspaces.insert_one({"workspace_id": "ws-1", "name": "WS", "slug": "ws"})
        await fake_db.projects.insert_one(
            {"_id": "proj-1", "workspace_id": "ws-1", "name": "P1", "is_active": True}
        )
        await fake_db.api_keys.insert_one(
            {
                "key_id": "k-1",
                "key_hash": hash_api_key("aegis_ingest_key"),
                "project_id": "proj-1",
                "workspace_id": "ws-1",
                "is_active": True,
            }
        )

    asyncio.run(_seed())
    client = TestClient(app)
    sdk_token = client.post(
        "/api/sdk/auth", headers={"Authorization": "Bearer aegis_ingest_key"}
    ).json()["sdk_token"]

    payload = {"context": {"execution_id": "exec-dedupe-1"}, "status": "SUCCESS"}
    headers = {"Authorization": f"Bearer {sdk_token}", "Idempotency-Key": "idem-exec-1"}

    r1 = client.post("/api/sdk/executions", json=payload, headers=headers)
    assert r1.status_code == 201
    r2 = client.post("/api/sdk/executions", json=payload, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["execution_id"] == "exec-dedupe-1"

    async def _count():
        return await fake_db.execution_reports.count_documents({"context.execution_id": "exec-dedupe-1"})

    assert asyncio.run(_count()) == 1


def test_3b_readyz_healthy_and_degraded(fake_db, monkeypatch):
    client = TestClient(app)
    r_ok = client.get("/readyz")
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "ready"

    def _broken_db():
        raise RuntimeError("mongo unreachable")

    monkeypatch.setattr("app.main.get_database", _broken_db)
    r_deg = client.get("/readyz")
    assert r_deg.status_code == 503
    assert r_deg.json()["status"] == "degraded"
