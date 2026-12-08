"""Phase 1 tests: HttpOnly cookies, CSRF, refresh rotation/revocation, opaque WS tickets, and health."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from starlette.testclient import TestClient

from app.database import setup_indexes
from app.main import app
from app.services.auth_service import get_password_hash


def _async_client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _seed_user_and_workspace(fake_db) -> dict[str, str]:
    now = datetime.now(timezone.utc)

    async def _pop():
        await setup_indexes()
        await fake_db.users.insert_one({
            "user_id": "u-cookie-1",
            "username": "cookieuser",
            "email": "cookie@example.com",
            "hashed_password": get_password_hash("StrongPass123!"),
            "is_active": True,
            "is_verified": True,
            "created_at": now,
        })
        await fake_db.users.insert_one({
            "user_id": "u-outsider",
            "username": "outsider",
            "email": "outsider@example.com",
            "hashed_password": get_password_hash("StrongPass123!"),
            "is_active": True,
            "is_verified": True,
            "created_at": now,
        })
        await fake_db.workspaces.insert_one({
            "workspace_id": "ws-cookie-1",
            "owner_id": "u-cookie-1",
            "name": "Cookie Workspace",
            "slug": "cookie-ws",
            "plan": "free",
            "is_active": True,
            "created_at": now,
        })
        await fake_db.projects.insert_one({
            "_id": "proj-cookie-1",
            "workspace_id": "ws-cookie-1",
            "owner_id": "u-cookie-1",
            "name": "Cookie Project",
            "description": "Test",
            "is_active": True,
            "created_at": now,
        })
        await fake_db.execution_reports.insert_one({
            "context": {
                "project_id": "proj-cookie-1",
                "workspace_id": "ws-cookie-1",
                "execution_id": "exec-cookie-1",
            },
            "status": "SUCCESS",
            "outcome": "SUCCESS",
            "timeline": [{"step": "init"}],
            "tool_calls": [{"tool": "search"}],
            "governance": {"decision": "ALLOW"},
            "metrics": {"cost": {"total_tokens": 10}},
            "audit": {"created_at": now.isoformat()},
        })

    asyncio.run(_pop())
    return {"workspace_id": "ws-cookie-1", "project_id": "proj-cookie-1"}


def test_cookie_login_csrf_refresh_rotation_and_logout_revocation(fake_db):
    _seed_user_and_workspace(fake_db)

    async def flow():
        async with _async_client() as client:
            r_login = await client.post(
                "/api/auth/login",
                json={"email": "cookie@example.com", "password": "StrongPass123!"},
                headers={"X-Auth-Transport": "cookie"},
            )
            assert r_login.status_code == 200
            body = r_login.json()
            assert body["token_type"] == "cookie"
            assert "access_token" not in body
            assert "refresh_token" not in body
            assert "aegis_access_token" in r_login.cookies
            assert "aegis_refresh_token" in r_login.cookies
            csrf_tok = r_login.cookies.get("aegis_csrf_token")
            assert csrf_tok

            # Cookie-authenticated GET works without Authorization header
            r_me = await client.get("/api/auth/me")
            assert r_me.status_code == 200
            assert r_me.json()["email"] == "cookie@example.com"

            # Execution detail sub-endpoints work (regression fix for positional user bug)
            r_tl = await client.get("/api/executions/exec-cookie-1/timeline")
            assert r_tl.status_code == 200
            assert r_tl.json() == [{"step": "init"}]

            # Cookie-authenticated POST without CSRF fails with 403
            r_no_csrf = await client.post(
                "/api/policies",
                json={"workspace_id": "ws-cookie-1", "name": "Test", "scope": "global", "description": "Desc"},
            )
            assert r_no_csrf.status_code == 403

            # With X-CSRF-Token it succeeds
            r_ok = await client.post(
                "/api/policies",
                json={"workspace_id": "ws-cookie-1", "name": "Test", "scope": "global", "description": "Desc"},
                headers={"X-CSRF-Token": csrf_tok},
            )
            assert r_ok.status_code == 201

            # Capture initial refresh cookie before rotating
            old_refresh_cookie = client.cookies.get("aegis_refresh_token")
            assert old_refresh_cookie

            # Refresh rotates refresh token & issues new cookies
            r_ref = await client.post(
                "/api/auth/refresh",
                headers={"X-CSRF-Token": csrf_tok, "X-Auth-Transport": "cookie"},
            )
            assert r_ref.status_code == 200
            assert r_ref.json()["token_type"] == "cookie"
            new_refresh_cookie = r_ref.cookies.get("aegis_refresh_token")
            new_csrf_tok = r_ref.cookies.get("aegis_csrf_token") or csrf_tok
            assert new_refresh_cookie and new_refresh_cookie != old_refresh_cookie

            # Replaying the old refresh token detects reuse and revokes the whole family
            r_replay = await client.post(
                "/api/auth/refresh",
                cookies={"aegis_refresh_token": old_refresh_cookie, "aegis_csrf_token": new_csrf_tok},
                headers={"X-CSRF-Token": new_csrf_tok},
            )
            assert r_replay.status_code == 401

            # Even the newer refresh token from the compromised family is now rejected
            r_after_compromise = await client.post(
                "/api/auth/refresh",
                cookies={"aegis_refresh_token": new_refresh_cookie, "aegis_csrf_token": new_csrf_tok},
                headers={"X-CSRF-Token": new_csrf_tok},
            )
            assert r_after_compromise.status_code == 401

            # Fresh login then logout revokes current access JTI immediately
            r_login2 = await client.post(
                "/api/auth/login",
                json={"email": "cookie@example.com", "password": "StrongPass123!"},
            )
            assert r_login2.status_code == 200
            access_jwt = r_login2.json()["access_token"]
            csrf2 = r_login2.cookies.get("aegis_csrf_token")

            r_logout = await client.post(
                "/api/auth/logout",
                headers={"Authorization": f"Bearer {access_jwt}", "X-CSRF-Token": csrf2},
            )
            assert r_logout.status_code == 200

            # Revoked access JWT is immediately rejected
            r_me_after_logout = await client.get(
                "/api/auth/me",
                headers={"Authorization": f"Bearer {access_jwt}"},
            )
            assert r_me_after_logout.status_code == 401

    asyncio.run(flow())


def test_opaque_ws_ticket_single_use_and_prod_query_token_blocked(fake_db, monkeypatch):
    _seed_user_and_workspace(fake_db)

    with TestClient(app) as client:
        r_login = client.post(
            "/api/auth/login",
            json={"email": "cookie@example.com", "password": "StrongPass123!"},
        )
        assert r_login.status_code == 200
        access_jwt = r_login.json()["access_token"]

        # Request opaque single-use WS ticket for workspace
        t_res = client.post(
            "/api/auth/ws-ticket",
            json={"scope": "workspace", "resource_id": "ws-cookie-1"},
            headers={"Authorization": f"Bearer {access_jwt}"},
        )
        assert t_res.status_code == 200
        ticket = t_res.json()["ticket"]
        assert ticket and ticket != access_jwt

        # Connecting with workspace ticket to project endpoint fails (4403 scope mismatch)
        with pytest.raises(Exception):
            with client.websocket_connect(f"/api/ws/project/proj-cookie-1?ticket={ticket}"):
                pass

        # Mint fresh ticket and connect to workspace WS -> succeeds
        t_res2 = client.post(
            "/api/auth/ws-ticket",
            json={"scope": "workspace", "resource_id": "ws-cookie-1"},
            headers={"Authorization": f"Bearer {access_jwt}"},
        )
        ticket2 = t_res2.json()["ticket"]
        with client.websocket_connect(f"/api/ws/workspace/ws-cookie-1?ticket={ticket2}") as ws:
            ws.send_json({"action": "ping"})
            assert ws.receive_json() == {"type": "pong"}

        # Replaying the same single-use ticket fails (4401)
        with pytest.raises(Exception):
            with client.websocket_connect(f"/api/ws/workspace/ws-cookie-1?ticket={ticket2}"):
                pass

        # In production, raw ?token= query param is rejected when no cookie/ticket is present
        monkeypatch.setenv("ENVIRONMENT", "production")
        client.cookies.clear()
        with pytest.raises(Exception):
            with client.websocket_connect(f"/api/ws/workspace/ws-cookie-1?token={access_jwt}"):
                pass

        # Project WS works with a project-scoped ticket even in production
        t_proj = client.post(
            "/api/auth/ws-ticket",
            json={"scope": "project", "resource_id": "proj-cookie-1"},
            headers={"Authorization": f"Bearer {access_jwt}"},
        )
        assert t_proj.status_code == 200
        with client.websocket_connect(
            f"/api/ws/project/proj-cookie-1?ticket={t_proj.json()['ticket']}"
        ) as pws:
            pws.send_json({"action": "ping"})
            assert pws.receive_json() == {"type": "pong"}


def test_healthz_and_readyz_endpoints(fake_db):
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        r_ready = client.get("/readyz")
        assert r_ready.status_code == 200
        assert r_ready.json()["status"] == "ready"
        assert r_ready.json()["checks"]["mongodb"] == "ok"
