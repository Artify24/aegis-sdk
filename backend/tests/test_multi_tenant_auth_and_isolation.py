"""Regression tests for P0-8..P0-13: tenant isolation, token types, roles, execution scoping, and auth hardening."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import httpx
import jwt
import pytest
from starlette.testclient import TestClient

from app.config import settings
from app.database import setup_indexes
from app.main import app
from app.services.auth_service import create_access_token, create_refresh_token
from app.services.sdk_auth_service import build_sdk_token


def _async_client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _seed_two_tenants(fake_db) -> dict[str, str]:
    now = datetime.now(timezone.utc)

    async def _pop():
        await setup_indexes()
        for uid, uname, email in (
            ("u-a", "alice", "alice@a.com"),
            ("u-a-mem", "alicia", "alicia@a.com"),
            ("u-a-view", "viewer_a", "view@a.com"),
            ("u-b", "bob", "bob@b.com"),
        ):
            await fake_db.users.insert_one({
                "user_id": uid,
                "username": uname,
                "email": email,
                "hashed_password": "x",
                "is_active": True,
                "created_at": now,
            })

        await fake_db.workspaces.insert_one({
            "workspace_id": "ws-a",
            "owner_id": "u-a",
            "name": "Tenant A",
            "slug": "tenant-a",
            "plan": "free",
            "is_active": True,
            "created_at": now,
        })
        await fake_db.workspaces.insert_one({
            "workspace_id": "ws-b",
            "owner_id": "u-b",
            "name": "Tenant B",
            "slug": "tenant-b",
            "plan": "free",
            "is_active": True,
            "created_at": now,
        })
        await fake_db.workspace_members.insert_one({
            "workspace_id": "ws-a", "user_id": "u-a-mem", "role": "member", "is_active": True
        })
        await fake_db.workspace_members.insert_one({
            "workspace_id": "ws-a", "user_id": "u-a-view", "role": "viewer", "is_active": True
        })
        await fake_db.projects.insert_one({
            "_id": "proj-a", "workspace_id": "ws-a", "owner_id": "u-a",
            "name": "Proj A", "description": "A", "is_active": True, "created_at": now,
        })
        await fake_db.projects.insert_one({
            "_id": "proj-b", "workspace_id": "ws-b", "owner_id": "u-b",
            "name": "Proj B", "description": "B", "is_active": True, "created_at": now,
        })

    asyncio.run(_pop())
    return {
        "a_jwt": create_access_token({"sub": "alice@a.com", "user_id": "u-a"}),
        "a_member_jwt": create_access_token({"sub": "alicia@a.com", "user_id": "u-a-mem"}),
        "a_viewer_jwt": create_access_token({"sub": "view@a.com", "user_id": "u-a-view"}),
        "b_jwt": create_access_token({"sub": "bob@b.com", "user_id": "u-b"}),
        "a_refresh": create_refresh_token({"sub": "alice@a.com", "user_id": "u-a"}),
        "a_sdk": build_sdk_token("proj-a", "ws-a", "key-a"),
        "b_sdk": build_sdk_token("proj-b", "ws-b", "key-b"),
    }


def test_p0_9_rejects_refresh_sdk_and_legacy_untyped_tokens(fake_db):
    tokens = _seed_two_tenants(fake_db)
    untyped_jwt = jwt.encode(
        {"sub": "alice@a.com", "user_id": "u-a"},
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )

    async def flow():
        async with _async_client() as client:
            for bad_tok in (tokens["a_refresh"], tokens["a_sdk"], untyped_jwt):
                for path in ("/api/workspaces", "/api/policies", "/api/logs", "/api/auth/me"):
                    res = await client.get(path, headers={"Authorization": f"Bearer {bad_tok}"})
                    assert res.status_code == 401, (path, bad_tok, res.text)

    asyncio.run(flow())

    with TestClient(app) as ws_client:
        with pytest.raises(Exception):
            with ws_client.websocket_connect(f"/api/ws/workspace/ws-a?token={tokens['a_refresh']}"):
                pass


def test_p0_8_and_p0_10_policies_logs_workspaces_tenant_and_role_isolation(fake_db):
    tokens = _seed_two_tenants(fake_db)

    async def flow():
        async with _async_client() as client:
            # Tenant A creates policy & log inside ws-a
            p_res = await client.post(
                "/api/policies",
                json={"workspace_id": "ws-a", "name": "No PII", "scope": "global", "description": "Block PII"},
                headers={"Authorization": f"Bearer {tokens['a_jwt']}"},
            )
            assert p_res.status_code == 201
            pol_id = p_res.json()["_id"] if "_id" in p_res.json() else p_res.json()["id"]

            l_res = await client.post(
                "/api/logs",
                json={"workspace_id": "ws-a", "level": "INFO", "source": "sdk", "message": "Tenant A log"},
                headers={"Authorization": f"Bearer {tokens['a_jwt']}"},
            )
            assert l_res.status_code == 201

            # Tenant B sees ZERO policies & logs from Tenant A, cannot mutate/delete
            b_pols = await client.get("/api/policies", headers={"Authorization": f"Bearer {tokens['b_jwt']}"})
            assert b_pols.status_code == 200 and b_pols.json() == []
            b_logs = await client.get("/api/logs", headers={"Authorization": f"Bearer {tokens['b_jwt']}"})
            assert b_logs.status_code == 200 and b_logs.json() == []
            assert (await client.put(
                f"/api/policies/{pol_id}",
                json={"name": "hijack"},
                headers={"Authorization": f"Bearer {tokens['b_jwt']}"},
            )).status_code == 403
            assert (await client.delete(
                f"/api/policies/{pol_id}",
                headers={"Authorization": f"Bearer {tokens['b_jwt']}"},
            )).status_code == 403
            assert (await client.get(
                "/api/policies?workspace_id=ws-a",
                headers={"Authorization": f"Bearer {tokens['b_jwt']}"},
            )).status_code == 403
            assert (await client.get(
                "/api/logs?workspace_id=ws-a",
                headers={"Authorization": f"Bearer {tokens['b_jwt']}"},
            )).status_code == 403

            # Workspace member/viewer RBAC works cleanly (not owner_id!)
            mem_ws = await client.get("/api/workspaces", headers={"Authorization": f"Bearer {tokens['a_member_jwt']}"})
            assert mem_ws.status_code == 200 and len(mem_ws.json()) == 1
            mem_projs = await client.get("/api/projects?workspace_id=ws-a", headers={"Authorization": f"Bearer {tokens['a_member_jwt']}"})
            assert mem_projs.status_code == 200 and len(mem_projs.json()) == 1

            # Viewer can read but cannot write policies, projects, or API keys
            view_pols = await client.get("/api/policies?workspace_id=ws-a", headers={"Authorization": f"Bearer {tokens['a_viewer_jwt']}"})
            assert view_pols.status_code == 200 and len(view_pols.json()) == 1
            assert (await client.post(
                "/api/policies",
                json={"workspace_id": "ws-a", "name": "Nope", "scope": "global", "description": "Forbidden"},
                headers={"Authorization": f"Bearer {tokens['a_viewer_jwt']}"},
            )).status_code == 403
            assert (await client.post(
                "/api/projects",
                json={"workspace_id": "ws-a", "name": "NopeProj", "description": "Forbidden"},
                headers={"Authorization": f"Bearer {tokens['a_viewer_jwt']}"},
            )).status_code == 403
            assert (await client.post(
                "/api/projects/proj-a/keys",
                json={"name": "NopeKey"},
                headers={"Authorization": f"Bearer {tokens['a_viewer_jwt']}"},
            )).status_code == 403

    asyncio.run(flow())


def test_p0_11_project_scoped_execution_idempotency_isolates_tenants(fake_db):
    tokens = _seed_two_tenants(fake_db)

    async def flow():
        async with _async_client() as client:
            r_a = await client.post(
                "/api/sdk/executions",
                json={"context": {"execution_id": "shared-exec-1"}, "prompt": "Tenant A secret", "status": "SUCCESS"},
                headers={"Authorization": f"Bearer {tokens['a_sdk']}"},
            )
            assert r_a.status_code == 201

            r_b = await client.post(
                "/api/sdk/executions",
                json={"context": {"execution_id": "shared-exec-1"}, "prompt": "Tenant B secret", "status": "BLOCKED"},
                headers={"Authorization": f"Bearer {tokens['b_sdk']}"},
            )
            assert r_b.status_code == 201

            # Each tenant retrieves ONLY its own report cleanly without overwriting the other
            detail_a = await client.get(
                "/api/executions/shared-exec-1",
                headers={"Authorization": f"Bearer {tokens['a_jwt']}"},
            )
            detail_b = await client.get(
                "/api/executions/shared-exec-1",
                headers={"Authorization": f"Bearer {tokens['b_jwt']}"},
            )
            assert detail_a.status_code == 200 and detail_a.json()["prompt"] == "Tenant A secret"
            assert detail_b.status_code == 200 and detail_b.json()["prompt"] == "Tenant B secret"

            # Retrying within Tenant A updates Tenant A idempotently without touching Tenant B
            retry_a = await client.post(
                "/api/sdk/executions",
                json={"context": {"execution_id": "shared-exec-1"}, "prompt": "Tenant A updated", "status": "SUCCESS"},
                headers={"Authorization": f"Bearer {tokens['a_sdk']}"},
            )
            assert retry_a.status_code == 201
            detail_a2 = await client.get("/api/executions/shared-exec-1", headers={"Authorization": f"Bearer {tokens['a_jwt']}"})
            detail_b2 = await client.get("/api/executions/shared-exec-1", headers={"Authorization": f"Bearer {tokens['b_jwt']}"})
            assert detail_a2.json()["prompt"] == "Tenant A updated"
            assert detail_b2.json()["prompt"] == "Tenant B secret"

    asyncio.run(flow())


def test_p0_13_auth_slug_collision_and_no_traceback_leak(fake_db, monkeypatch):
    asyncio.run(setup_indexes())

    async def flow():
        async with _async_client() as client:
            # Register two users whose sanitized slugs collide ("john-doe-workspace")
            r1 = await client.post(
                "/api/auth/register",
                json={"username": "john.doe", "email": "j1@example.com", "password": "Password123!"},
            )
            r2 = await client.post(
                "/api/auth/register",
                json={"username": "john_doe", "email": "j2@example.com", "password": "Password123!"},
            )
            assert r1.status_code == 200
            assert r2.status_code == 200

            # Force internal error during login -> must NOT leak Python traceback
            async def _boom(*args, **kwargs):
                raise RuntimeError("secret-db-connection-string")

            monkeypatch.setattr(fake_db.users, "find_one", _boom)
            r_err = await client.post(
                "/api/auth/login",
                json={"email": "j1@example.com", "password": "Password123!"},
            )
            assert r_err.status_code == 500
            body_text = r_err.text
            assert "Traceback" not in body_text
            assert "secret-db-connection-string" not in body_text
            assert r_err.json()["detail"] == "Authentication service error"

    asyncio.run(flow())
