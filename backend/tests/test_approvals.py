"""Comprehensive backend approval API, concurrency race, TTL, auth, and WebSocket tests."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import httpx
import pytest
from starlette.testclient import TestClient

from app.database import setup_indexes
from app.main import app
from app.services.approval_service import (
    MAX_PENDING_PER_PROJECT,
    MAX_PENDING_PER_SESSION,
    canonical_receipt_signing_bytes,
    expire_stale_approvals,
    redact_args_preview,
    validate_approval_signing_config,
)
from conftest import TEST_APPROVAL_KEY_ID, TEST_APPROVAL_PUBLIC_KEY_B64U
from app.services.auth_service import create_access_token
from app.services.sdk_auth_service import build_sdk_token


def _seed_entities(db) -> dict[str, Any]:
    now = datetime.now(timezone.utc)

    async def _populate():
        await setup_indexes()
        await db.users.insert_one({
            "user_id": "u-owner",
            "username": "owner",
            "email": "owner@example.com",
            "hashed_password": "x",
            "is_active": True,
        })
        await db.users.insert_one({
            "user_id": "u-approver",
            "username": "approver",
            "email": "approver@example.com",
            "hashed_password": "x",
            "is_active": True,
        })
        await db.users.insert_one({
            "user_id": "u-viewer",
            "username": "viewer",
            "email": "viewer@example.com",
            "hashed_password": "x",
            "is_active": True,
        })
        await db.users.insert_one({
            "user_id": "u-outsider",
            "username": "outsider",
            "email": "outsider@example.com",
            "hashed_password": "x",
            "is_active": True,
        })
        await db.workspaces.insert_one({
            "workspace_id": "ws-1",
            "owner_id": "u-owner",
            "name": "Primary Workspace",
            "slug": "primary",
            "created_at": now,
            "is_active": True,
        })
        await db.workspace_members.insert_one({
            "workspace_id": "ws-1",
            "user_id": "u-approver",
            "role": "approver",
            "is_active": True,
        })
        await db.workspace_members.insert_one({
            "workspace_id": "ws-1",
            "user_id": "u-viewer",
            "role": "viewer",
            "is_active": True,
        })
        await db.projects.insert_one({
            "_id": "proj-1",
            "workspace_id": "ws-1",
            "owner_id": "u-owner",
            "name": "Agent App",
            "description": "Test",
            "is_active": True,
            "created_at": now,
        })
        await db.projects.insert_one({
            "_id": "proj-other",
            "workspace_id": "ws-other",
            "owner_id": "u-outsider",
            "name": "Other App",
            "description": "Other",
            "is_active": True,
            "created_at": now,
        })

    asyncio.run(_populate())
    return {
        "owner_jwt": create_access_token({"sub": "owner@example.com", "user_id": "u-owner"}),
        "approver_jwt": create_access_token({"sub": "approver@example.com", "user_id": "u-approver"}),
        "viewer_jwt": create_access_token({"sub": "viewer@example.com", "user_id": "u-viewer"}),
        "outsider_jwt": create_access_token({"sub": "outsider@example.com", "user_id": "u-outsider"}),
        "sdk_token": build_sdk_token(project_id="proj-1", workspace_id="ws-1", key_id="key-1"),
        "other_sdk_token": build_sdk_token(project_id="proj-other", workspace_id="ws-other", key_id="key-2"),
    }


def _sample_sdk_payload(**overrides) -> dict:
    args_hash = hashlib.sha256(b'transfer_money\x00{"amount":5000}').hexdigest()
    base = {
        "execution_id": "exec-1",
        "session_id": "sess-1",
        "tool_call_id": "tc-1",
        "tool_name": "transfer_money",
        "args_hash": args_hash,
        "args_preview": {"amount": 5000, "api_key": "sk-supersecret1234567890", "recipient": "Alice"},
        "client_nonce": "nonce-12345678",
        "idempotency_key": "idem-1",
        "risk_level": "HIGH",
        "risk_score": 0.9,
        "reason": "High value transfer exceeds threshold",
        "policy_rules": ["Require approval above $1000"],
        "ttl_seconds": 300,
    }
    base.update(overrides)
    return base


def _async_client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


class TestApprovalsLifecycleAndBinding:
    def test_create_list_count_approve_receipt_and_audit(self, fake_db):
        tokens = _seed_entities(fake_db)

        async def flow():
            async with _async_client() as client:
                r = await client.post(
                    "/api/sdk/approvals",
                    json=_sample_sdk_payload(),
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert r.status_code == 201
                created = r.json()
                assert created["status"] == "PENDING"
                assert created["args_preview"]["api_key"] == "[REDACTED]"
                apr_id = created["approval_id"]

                # Pending count reflects 1
                cnt = await client.get(
                    "/api/approvals/count",
                    headers={"Authorization": f"Bearer {tokens['viewer_jwt']}"},
                )
                assert cnt.status_code == 200
                assert cnt.json()["pending"] == 1

                # List pending queue
                lst = await client.get(
                    "/api/approvals?status=PENDING",
                    headers={"Authorization": f"Bearer {tokens['approver_jwt']}"},
                )
                assert lst.status_code == 200
                assert len(lst.json()["data"]) == 1

                # Approver grants request with Idempotency-Key
                dec = await client.post(
                    f"/api/approvals/{apr_id}/decision",
                    json={"decision": "APPROVE", "reason": "Verified CFO instruction"},
                    headers={
                        "Authorization": f"Bearer {tokens['approver_jwt']}",
                        "Idempotency-Key": "click-1",
                    },
                )
                assert dec.status_code == 200
                decided = dec.json()
                assert decided["status"] == "APPROVED"
                receipt = decided["receipt"]
                assert receipt["approval_id"] == apr_id
                assert receipt["tool_name"] == "transfer_money"
                assert receipt["client_nonce"] == "nonce-12345678"
                assert receipt["key_id"] == TEST_APPROVAL_KEY_ID
                assert receipt["signature_algorithm"] == "Ed25519"
                sig_raw = receipt["signature"]
                pub_bytes = base64.urlsafe_b64decode(TEST_APPROVAL_PUBLIC_KEY_B64U + "=" * (-len(TEST_APPROVAL_PUBLIC_KEY_B64U) % 4))
                sig_bytes = base64.urlsafe_b64decode(sig_raw + "=" * (-len(sig_raw) % 4))
                Ed25519PublicKey.from_public_bytes(pub_bytes).verify(
                    sig_bytes,
                    canonical_receipt_signing_bytes(receipt),
                )

                # Same Idempotency-Key retry with same decision returns 200 cleanly
                dec_retry = await client.post(
                    f"/api/approvals/{apr_id}/decision",
                    json={"decision": "APPROVE"},
                    headers={
                        "Authorization": f"Bearer {tokens['approver_jwt']}",
                        "Idempotency-Key": "click-1",
                    },
                )
                assert dec_retry.status_code == 200

                # Conflicting decision even with same Idempotency-Key returns 409
                dec_conflict = await client.post(
                    f"/api/approvals/{apr_id}/decision",
                    json={"decision": "DENY"},
                    headers={
                        "Authorization": f"Bearer {tokens['approver_jwt']}",
                        "Idempotency-Key": "click-1",
                    },
                )
                assert dec_conflict.status_code == 409

                # SDK fetches decision and sees receipt
                poll = await client.get(
                    f"/api/sdk/approvals/{apr_id}",
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert poll.status_code == 200
                assert poll.json()["status"] == "APPROVED"
                assert poll.json()["receipt"]["signature"] == receipt["signature"]

        asyncio.run(flow())
        events = [d["event_type"] for d in fake_db.audit_log._docs]
        assert "APPROVAL_CREATED" in events
        assert "APPROVAL_APPROVED" in events


class TestApprovalsAuthMatrix:
    def test_viewer_and_outsider_and_sdk_boundaries(self, fake_db):
        tokens = _seed_entities(fake_db)

        async def flow():
            async with _async_client() as client:
                # Dashboard JWT rejected on SDK endpoint
                r_bad = await client.post(
                    "/api/sdk/approvals",
                    json=_sample_sdk_payload(),
                    headers={"Authorization": f"Bearer {tokens['owner_jwt']}"},
                )
                assert r_bad.status_code == 401

                # SDK token rejected on Dashboard endpoint
                r_sdk_dash = await client.get(
                    "/api/approvals",
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert r_sdk_dash.status_code == 401

                created = (
                    await client.post(
                        "/api/sdk/approvals",
                        json=_sample_sdk_payload(),
                        headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                    )
                ).json()
                apr_id = created["approval_id"]

                # Viewer cannot decide -> 403
                r_view = await client.post(
                    f"/api/approvals/{apr_id}/decision",
                    json={"decision": "APPROVE"},
                    headers={"Authorization": f"Bearer {tokens['viewer_jwt']}"},
                )
                assert r_view.status_code == 403

                # Outsider cannot read or decide -> 403
                assert (
                    await client.get(
                        f"/api/approvals/{apr_id}",
                        headers={"Authorization": f"Bearer {tokens['outsider_jwt']}"},
                    )
                ).status_code == 403
                assert (
                    await client.post(
                        f"/api/approvals/{apr_id}/decision",
                        json={"decision": "APPROVE"},
                        headers={"Authorization": f"Bearer {tokens['outsider_jwt']}"},
                    )
                ).status_code == 403

                # Cross-project SDK cannot read or cancel -> 403
                assert (
                    await client.get(
                        f"/api/sdk/approvals/{apr_id}",
                        headers={"Authorization": f"Bearer {tokens['other_sdk_token']}"},
                    )
                ).status_code == 403
                assert (
                    await client.post(
                        f"/api/sdk/approvals/{apr_id}/cancel",
                        headers={"Authorization": f"Bearer {tokens['other_sdk_token']}"},
                    )
                ).status_code == 403

        asyncio.run(flow())


class TestRacesIdempotencyCapsAndExpiry:
    def test_concurrent_double_decision_exactly_one_wins(self, fake_db):
        tokens = _seed_entities(fake_db)

        async def flow():
            async with _async_client() as client:
                apr_id = (
                    await client.post(
                        "/api/sdk/approvals",
                        json=_sample_sdk_payload(),
                        headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                    )
                ).json()["approval_id"]

                r1, r2 = await asyncio.gather(
                    client.post(
                        f"/api/approvals/{apr_id}/decision",
                        json={"decision": "APPROVE"},
                        headers={"Authorization": f"Bearer {tokens['owner_jwt']}"},
                    ),
                    client.post(
                        f"/api/approvals/{apr_id}/decision",
                        json={"decision": "DENY"},
                        headers={"Authorization": f"Bearer {tokens['approver_jwt']}"},
                    ),
                )
                codes = sorted([r1.status_code, r2.status_code])
                assert codes == [200, 409]

        asyncio.run(flow())

    def test_sdk_create_idempotency_and_conflict(self, fake_db):
        tokens = _seed_entities(fake_db)

        async def flow():
            async with _async_client() as client:
                p = _sample_sdk_payload()
                r1 = await client.post(
                    "/api/sdk/approvals",
                    json=p,
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                r2 = await client.post(
                    "/api/sdk/approvals",
                    json=p,
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert r1.status_code == 201
                assert r2.status_code == 200
                assert r1.json()["approval_id"] == r2.json()["approval_id"]

                # Reusing same idempotency_key with different tool_name -> 409
                bad = _sample_sdk_payload(tool_name="delete_database")
                r3 = await client.post(
                    "/api/sdk/approvals",
                    json=bad,
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert r3.status_code == 409

        asyncio.run(flow())

    def test_session_and_project_queue_caps_return_429(self, fake_db):
        tokens = _seed_entities(fake_db)

        async def flow():
            async with _async_client() as client:
                for i in range(MAX_PENDING_PER_SESSION):
                    res = await client.post(
                        "/api/sdk/approvals",
                        json=_sample_sdk_payload(
                            execution_id=f"ex-{i}",
                            tool_call_id=f"tc-{i}",
                            idempotency_key=f"idem-s-{i}",
                        ),
                        headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                    )
                    assert res.status_code == 201

                over_sess = await client.post(
                    "/api/sdk/approvals",
                    json=_sample_sdk_payload(
                        execution_id="ex-over",
                        tool_call_id="tc-over",
                        idempotency_key="idem-s-over",
                    ),
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert over_sess.status_code == 429

                # Different sessions fill up to MAX_PENDING_PER_PROJECT (10 already created)
                for j in range(MAX_PENDING_PER_SESSION, MAX_PENDING_PER_PROJECT):
                    res = await client.post(
                        "/api/sdk/approvals",
                        json=_sample_sdk_payload(
                            session_id=f"sess-batch-{j // 5}",
                            execution_id=f"ex-p-{j}",
                            tool_call_id=f"tc-p-{j}",
                            idempotency_key=f"idem-p-{j}",
                        ),
                        headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                    )
                    assert res.status_code == 201

                over_proj = await client.post(
                    "/api/sdk/approvals",
                    json=_sample_sdk_payload(
                        session_id="sess-fresh",
                        execution_id="ex-p-over",
                        tool_call_id="tc-p-over",
                        idempotency_key="idem-p-over",
                    ),
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert over_proj.status_code == 429

        asyncio.run(flow())

    def test_expiry_returns_410_and_sweeper_transitions(self, fake_db):
        tokens = _seed_entities(fake_db)

        async def flow():
            async with _async_client() as client:
                created = (
                    await client.post(
                        "/api/sdk/approvals",
                        json=_sample_sdk_payload(),
                        headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                    )
                ).json()
                apr_id = created["approval_id"]

                # Simulate wall-clock expiry in MongoDB
                past = datetime.now(timezone.utc) - timedelta(seconds=5)
                await fake_db.approvals.update_one({"approval_id": apr_id}, {"$set": {"expires_at": past}})

                # Decision on expired request -> 410 Gone
                dec = await client.post(
                    f"/api/approvals/{apr_id}/decision",
                    json={"decision": "APPROVE"},
                    headers={"Authorization": f"Bearer {tokens['owner_jwt']}"},
                )
                assert dec.status_code == 410

                # Create second and expire via background sweeper
                apr2 = (
                    await client.post(
                        "/api/sdk/approvals",
                        json=_sample_sdk_payload(tool_call_id="tc-2", idempotency_key="idem-2"),
                        headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                    )
                ).json()["approval_id"]
                await fake_db.approvals.update_one({"approval_id": apr2}, {"$set": {"expires_at": past}})
                count = await expire_stale_approvals(fake_db)
                assert count == 1
                doc2 = await fake_db.approvals.find_one({"approval_id": apr2})
                assert doc2["status"] == "EXPIRED"

        asyncio.run(flow())

    def test_cancel_and_session_cancel(self, fake_db):
        tokens = _seed_entities(fake_db)

        async def flow():
            async with _async_client() as client:
                r1 = (
                    await client.post(
                        "/api/sdk/approvals",
                        json=_sample_sdk_payload(tool_call_id="tc-1", idempotency_key="idem-c1"),
                        headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                    )
                ).json()["approval_id"]
                r2 = (
                    await client.post(
                        "/api/sdk/approvals",
                        json=_sample_sdk_payload(tool_call_id="tc-2", idempotency_key="idem-c2"),
                        headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                    )
                ).json()["approval_id"]

                c1 = await client.post(
                    f"/api/sdk/approvals/{r1}/cancel",
                    json={"reason": "SDK timeout"},
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert c1.status_code == 200
                assert c1.json()["status"] == "CANCELLED"

                c_all = await client.post(
                    "/api/sdk/approvals/cancel-session",
                    json={"execution_id": "exec-1", "reason": "Kill switch activated"},
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert c_all.status_code == 200
                assert c_all.json()["cancelled"] == 1
                doc2 = await fake_db.approvals.find_one({"approval_id": r2})
                assert doc2["status"] == "CANCELLED"

        asyncio.run(flow())


class TestWorkspaceWebSocket:
    def test_ws_auth_and_live_approval_events(self, fake_db):
        tokens = _seed_entities(fake_db)

        with TestClient(app) as client:
            # Missing or bad token -> rejected with 4401
            with pytest.raises(Exception):
                with client.websocket_connect("/api/ws/workspace/ws-1?token=bad"):
                    pass

            # Outsider -> rejected with 4403
            with pytest.raises(Exception):
                with client.websocket_connect(f"/api/ws/workspace/ws-1?token={tokens['outsider_jwt']}"):
                    pass

            # Authorized workspace member receives created + updated events cleanly
            with client.websocket_connect(f"/api/ws/workspace/ws-1?token={tokens['approver_jwt']}") as ws:
                ws.send_json({"action": "ping"})
                assert ws.receive_json() == {"type": "pong"}

                r = client.post(
                    "/api/sdk/approvals",
                    json=_sample_sdk_payload(),
                    headers={"Authorization": f"Bearer {tokens['sdk_token']}"},
                )
                assert r.status_code == 201
                apr_id = r.json()["approval_id"]

                ev1 = ws.receive_json()
                ev2 = ws.receive_json()
                assert {ev1["type"], ev2["type"]} == {"approval.created", "approval.count"}

                d = client.post(
                    f"/api/approvals/{apr_id}/decision",
                    json={"decision": "DENY", "reason": "Not authorized"},
                    headers={"Authorization": f"Bearer {tokens['owner_jwt']}"},
                )
                assert d.status_code == 200
                ev3 = ws.receive_json()
                ev4 = ws.receive_json()
                assert {ev3["type"], ev4["type"]} == {"approval.updated", "approval.count"}


def test_redact_args_preview_scrubs_secrets():
    out = redact_args_preview({
        "password": "secret",
        "nested": {"authorization": "Bearer abc", "token": "xyz", "note": "key sk-1234567890abcdef"},
        "long": "A" * 400,
    })
    assert out["password"] == "[REDACTED]"
    assert out["nested"]["authorization"] == "[REDACTED]"
    assert out["nested"]["token"] == "[REDACTED]"
    assert "sk-1234567890abcdef" not in out["nested"]["note"]
    assert len(out["long"]) == 300


def test_missing_ed25519_signing_key_fails_startup_validation(monkeypatch):
    monkeypatch.delenv("APPROVAL_RECEIPT_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("APPROVAL_RECEIPT_KEY_ID", raising=False)
    from app import config

    monkeypatch.setattr(config.settings, "APPROVAL_RECEIPT_PRIVATE_KEY", None)
    monkeypatch.setattr(config.settings, "APPROVAL_RECEIPT_KEY_ID", None)
    with pytest.raises(RuntimeError, match="APPROVAL_RECEIPT_PRIVATE_KEY"):
        validate_approval_signing_config()
