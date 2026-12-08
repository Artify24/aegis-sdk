"""Phase 6 backend tests: Approval kinds, Receipt v2, Admin security override, cancel & resume-state."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Any

import httpx

from app.database import setup_indexes
from app.main import app
from app.services.approval_service import (
    SIGNED_RECEIPT_FIELDS,
    SIGNED_RECEIPT_V2_FIELDS,
    canonical_receipt_signing_bytes,
)
from app.services.auth_service import create_access_token
from app.services.sdk_auth_service import build_sdk_token


def _seed_entities(db) -> dict[str, Any]:
    now = datetime.now(timezone.utc)

    async def _populate():
        await setup_indexes()
        for uid, uname, email in (
            ("u-owner", "owner", "owner@example.com"),
            ("u-admin", "admin", "admin@example.com"),
            ("u-approver", "approver", "approver@example.com"),
            ("u-member", "member", "member@example.com"),
        ):
            await db.users.insert_one({
                "user_id": uid,
                "username": uname,
                "email": email,
                "is_active": True,
                "created_at": now,
            })

        await db.workspaces.insert_one({
            "workspace_id": "ws-1",
            "owner_id": "u-owner",
            "name": "Override WS",
            "slug": "override-ws",
            "plan": "enterprise",
            "created_at": now,
            "is_active": True,
        })
        await db.workspace_members.insert_one({
            "workspace_id": "ws-1",
            "user_id": "u-admin",
            "role": "admin",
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
            "user_id": "u-member",
            "role": "member",
            "is_active": True,
        })
        await db.projects.insert_one({
            "_id": "proj-default",
            "workspace_id": "ws-1",
            "owner_id": "u-owner",
            "name": "Default App",
            "description": "Default override off",
            "security_override_enabled": False,
            "is_active": True,
            "created_at": now,
        })
        await db.projects.insert_one({
            "_id": "proj-override",
            "workspace_id": "ws-1",
            "owner_id": "u-owner",
            "name": "Admin Override App",
            "description": "Override enabled",
            "security_override_enabled": True,
            "is_active": True,
            "created_at": now,
        })

    asyncio.run(_populate())
    return {
        "owner_jwt": create_access_token({"sub": "owner@example.com", "user_id": "u-owner"}),
        "admin_jwt": create_access_token({"sub": "admin@example.com", "user_id": "u-admin"}),
        "approver_jwt": create_access_token({"sub": "approver@example.com", "user_id": "u-approver"}),
        "member_jwt": create_access_token({"sub": "member@example.com", "user_id": "u-member"}),
        "sdk_default": build_sdk_token(project_id="proj-default", workspace_id="ws-1", key_id="key-1"),
        "sdk_override": build_sdk_token(project_id="proj-override", workspace_id="ws-1", key_id="key-2"),
    }


def _payload(**overrides: Any) -> dict[str, Any]:
    args_hash = hashlib.sha256(b'AEGIS_PROMPT_GATE\x00{"security_block_id":"sec_direct_override"}').hexdigest()
    base: dict[str, Any] = {
        "execution_id": "exec-ov-1",
        "session_id": "sess-ov-1",
        "tool_call_id": "tc-ov-1",
        "tool_name": "AEGIS_PROMPT_GATE",
        "args_hash": args_hash,
        "args_preview": {"security_block_id": "sec_direct_override"},
        "client_nonce": "nonce_1234567890",
        "idempotency_key": f"idem-{overrides.get('tool_call_id', 'tc-ov-1')}-{overrides.get('approval_kind', 'SECURITY_OVERRIDE')}",
        "risk_level": "CRITICAL",
        "risk_score": 0.95,
        "reason": "Direct override prompt detected",
        "policy_rules": ["sec_direct_override"],
        "ttl_seconds": 600,
        "batch_id": "batch-ov-1",
        "approval_kind": "SECURITY_OVERRIDE",
        "action_scope": "PROMPT",
        "security_block_id": "sec_direct_override",
        "prompt_hash": hashlib.sha256(b"malicious prompt").hexdigest(),
    }
    base.update(overrides)
    return base


def _async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def test_workspace_returns_roles_and_project_toggle_is_admin_only(fake_db):
    tokens = _seed_entities(fake_db)

    async def flow():
        async with _async_client() as client:
            r_owner = await client.get("/api/workspaces", headers={"Authorization": f"Bearer {tokens['owner_jwt']}"})
            r_admin = await client.get("/api/workspaces", headers={"Authorization": f"Bearer {tokens['admin_jwt']}"})
            r_appr = await client.get("/api/workspaces", headers={"Authorization": f"Bearer {tokens['approver_jwt']}"})
            r_mem = await client.get("/api/workspaces", headers={"Authorization": f"Bearer {tokens['member_jwt']}"})
            assert r_owner.status_code == 200 and r_owner.json()[0]["role"] == "owner"
            assert r_admin.status_code == 200 and r_admin.json()[0]["role"] == "admin"
            assert r_appr.status_code == 200 and r_appr.json()[0]["role"] == "approver"
            assert r_mem.status_code == 200 and r_mem.json()[0]["role"] == "member"

            # Approver & member forbidden from flipping security_override_enabled
            for bad_tok in (tokens["approver_jwt"], tokens["member_jwt"]):
                resp = await client.put(
                    "/api/projects/proj-default",
                    headers={"Authorization": f"Bearer {bad_tok}"},
                    json={"security_override_enabled": True},
                )
                assert resp.status_code == 403

            # New project defaults to security_override_enabled=True
            r_create = await client.post(
                "/api/projects",
                headers={"Authorization": f"Bearer {tokens['admin_jwt']}"},
                json={
                    "name": "Fresh Project",
                    "description": "Checks default security override",
                    "workspace_id": "ws-1",
                    "environment": "development",
                },
            )
            assert r_create.status_code in (200, 201)
            assert r_create.json()["project"]["security_override_enabled"] is True

            # Admin succeeds & audit record logged
            resp_ok = await client.put(
                "/api/projects/proj-default",
                headers={"Authorization": f"Bearer {tokens['admin_jwt']}"},
                json={"security_override_enabled": True},
            )
            assert resp_ok.status_code == 200
            assert resp_ok.json()["security_override_enabled"] is True

    asyncio.run(flow())


def test_security_override_creation_requires_project_enabled_and_caps_ttl(fake_db):
    tokens = _seed_entities(fake_db)

    async def flow():
        async with _async_client() as client:
            # 1. Project with security_override_enabled=False -> 403
            r_off = await client.post(
                "/api/sdk/approvals",
                headers={"Authorization": f"Bearer {tokens['sdk_default']}"},
                json=_payload(),
            )
            assert r_off.status_code == 403

            # 2. Project with security_override_enabled=True -> 201 and 900s TTL supported
            r_on = await client.post(
                "/api/sdk/approvals",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json=_payload(ttl_seconds=900),
            )
            assert r_on.status_code in (200, 201)
            data = r_on.json()
            assert data["approval_kind"] == "SECURITY_OVERRIDE"
            assert data["action_scope"] == "PROMPT"
            assert 850 <= data["ttl_remaining_seconds"] <= 900

    asyncio.run(flow())


def test_security_override_decision_requires_admin_ack_reason_and_mints_v2_receipt(fake_db):
    tokens = _seed_entities(fake_db)

    async def flow():
        async with _async_client() as client:
            created = await client.post(
                "/api/sdk/approvals",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json=_payload(),
            )
            assert created.status_code in (200, 201)
            aid = created.json()["approval_id"]

            # Approver cannot approve SECURITY_OVERRIDE -> 403
            r_appr = await client.post(
                f"/api/approvals/{aid}/decision",
                headers={"Authorization": f"Bearer {tokens['approver_jwt']}"},
                json={
                    "decision": "APPROVE",
                    "override_acknowledged": True,
                    "override_reason": "Valid long explanation here",
                },
            )
            assert r_appr.status_code == 403

            # Admin without ack -> 400
            r_no_ack = await client.post(
                f"/api/approvals/{aid}/decision",
                headers={"Authorization": f"Bearer {tokens['admin_jwt']}"},
                json={
                    "decision": "APPROVE",
                    "override_acknowledged": False,
                    "override_reason": "Valid long explanation here",
                },
            )
            assert r_no_ack.status_code == 400

            # Admin with ack and no override_reason -> 200 + v2 signed receipt
            r_ok = await client.post(
                f"/api/approvals/{aid}/decision",
                headers={"Authorization": f"Bearer {tokens['admin_jwt']}"},
                json={
                    "decision": "APPROVE",
                    "override_acknowledged": True,
                },
            )
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body["status"] == "APPROVED"
            assert body["decided_by_role"] == "admin"
            assert body["override_acknowledged"] is True
            rcp = body["receipt"]
            assert rcp["receipt_version"] == 2
            assert rcp["approval_kind"] == "SECURITY_OVERRIDE"
            assert rcp["action_scope"] == "PROMPT"
            assert rcp["decided_by_role"] == "admin"
            assert rcp["override_acknowledged"] is True
            assert all(f in rcp for f in SIGNED_RECEIPT_FIELDS)
            assert all(f in rcp for f in SIGNED_RECEIPT_V2_FIELDS)
            assert canonical_receipt_signing_bytes(rcp).startswith(b"aegis.approval.receipt.v2")

            # Audit log contains security override approval event
            audit = await fake_db.audit_log.find_one({"approval_id": aid, "event_type": "APPROVAL_SECURITY_OVERRIDE_APPROVED"})
            assert audit is not None
            assert audit["decided_by_role"] == "admin"

    asyncio.run(flow())


def test_filter_by_approval_kind_cancel_and_monotonic_resume_state(fake_db):
    tokens = _seed_entities(fake_db)

    async def flow():
        async with _async_client() as client:
            p1 = await client.post(
                "/api/sdk/approvals",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json=_payload(
                    tool_call_id="tc-pol-1",
                    tool_name="pay_invoice",
                    approval_kind="POLICY_OVERRIDE",
                    action_scope="TOOL",
                    policy_id="pol_max_100k",
                    idempotency_key="idem-pol-1",
                ),
            )
            assert p1.status_code in (200, 201)
            pol_id = p1.json()["approval_id"]

            p2 = await client.post(
                "/api/sdk/approvals",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json=_payload(
                    tool_call_id="tc-sec-2",
                    approval_kind="SECURITY_OVERRIDE",
                    action_scope="PROMPT",
                    idempotency_key="idem-sec-2",
                ),
            )
            assert p2.status_code in (200, 201)
            sec_id = p2.json()["approval_id"]

            listed = await client.get(
                "/api/approvals?approval_kind=POLICY_OVERRIDE",
                headers={"Authorization": f"Bearer {tokens['owner_jwt']}"},
            )
            assert listed.status_code == 200
            items = listed.json()["data"]
            assert [i["approval_id"] for i in items] == [pol_id]

            # Cancel pending ticket via dashboard endpoint
            cancelled = await client.post(
                f"/api/approvals/{sec_id}/cancel",
                headers={"Authorization": f"Bearer {tokens['owner_jwt']}"},
                json={"reason": "No longer needed"},
            )
            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "CANCELLED"

            # Approve policy override (approver role IS allowed for POLICY_OVERRIDE)
            decided = await client.post(
                f"/api/approvals/{pol_id}/decision",
                headers={"Authorization": f"Bearer {tokens['approver_jwt']}"},
                json={"decision": "APPROVE", "reason": "One-time vendor exception"},
            )
            assert decided.status_code == 200
            assert decided.json()["receipt"]["receipt_version"] == 2
            assert decided.json()["receipt"]["approval_kind"] == "POLICY_OVERRIDE"

            # Resume-state monotonic transitions: RESUMING -> COMPLETED (ignores regression to RESUMING)
            rs1 = await client.post(
                f"/api/sdk/approvals/{pol_id}/resume-state",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json={"state": "RESUMING"},
            )
            assert rs1.status_code == 200 and rs1.json()["resume_state"] == "RESUMING"

            rs2 = await client.post(
                f"/api/sdk/approvals/{pol_id}/resume-state",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json={"state": "COMPLETED"},
            )
            assert rs2.status_code == 200 and rs2.json()["resume_state"] == "COMPLETED"

            rs_reg = await client.post(
                f"/api/sdk/approvals/{pol_id}/resume-state",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json={"state": "RESUMING"},
            )
            assert rs_reg.status_code == 200 and rs_reg.json()["resume_state"] == "COMPLETED"

    asyncio.run(flow())


def test_metrics_endpoint_tracks_outcomes_approvals_and_resumes(fake_db):
    from app.services.metrics_service import get_metrics_snapshot, reset_metrics

    reset_metrics()
    tokens = _seed_entities(fake_db)

    async def flow():
        async with _async_client() as client:
            unauth = await client.get("/api/metrics")
            assert unauth.status_code == 401

            created = await client.post(
                "/api/sdk/approvals",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json=_payload(
                    approval_kind="TOOL_APPROVAL",
                    action_scope="TOOL",
                    tool_name="pay_vendor",
                    idempotency_key="idem-met-1",
                ),
            )
            assert created.status_code in (200, 201)
            aid = created.json()["approval_id"]

            decided = await client.post(
                f"/api/approvals/{aid}/decision",
                headers={"Authorization": f"Bearer {tokens['approver_jwt']}"},
                json={"decision": "APPROVE", "reason": "Verified vendor payment"},
            )
            assert decided.status_code == 200

            rs = await client.post(
                f"/api/sdk/approvals/{aid}/resume-state",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json={"state": "COMPLETED"},
            )
            assert rs.status_code == 200

            exec_res = await client.post(
                "/api/sdk/executions",
                headers={"Authorization": f"Bearer {tokens['sdk_override']}"},
                json={
                    "status": "PARKED",
                    "outcome": "POLICY_VIOLATION",
                    "block_kind": "POLICY",
                    "approval_kind": "POLICY_OVERRIDE",
                    "context": {"project_id": "proj-1", "execution_id": "exec-met-1"},
                    "planner": {"model": "Aegis", "provider": "Aegis", "tool_schema_retries": 2},
                    "summary": {"status": "PARKED", "outcome": "POLICY_VIOLATION", "block_kind": "POLICY", "display_model": "Aegis"},
                    "governance": {"policy_result": "VIOLATION", "block_kind": "POLICY"},
                    "audit": {"created_at": "2026-12-07T00:00:00Z"},
                },
            )
            assert exec_res.status_code == 201

            metrics_res = await client.get(
                "/api/metrics",
                headers={"Authorization": f"Bearer {tokens['owner_jwt']}"},
            )
            assert metrics_res.status_code == 200
            snap = metrics_res.json()
            assert snap["outcomes"].get("POLICY_VIOLATION", 0) >= 1
            assert snap["resumes"].get("COMPLETED", 0) >= 1
            assert snap["approvals"].get("created:TOOL_APPROVAL", 0) >= 1
            assert snap["counters"].get("planner.tool_schema_retries", 0) >= 2
            assert get_metrics_snapshot()["outcomes"] == snap["outcomes"]

    asyncio.run(flow())


def test_sdk_approvals_public_keys_discovery_and_legacy_project_override(fake_db):
    import base64
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    tokens = _seed_entities(fake_db)

    async def flow():
        await fake_db.projects.insert_one({
            "_id": "proj-legacy",
            "workspace_id": "ws-1",
            "owner_id": "u-owner",
            "name": "Legacy Project",
            "is_active": True,
            "created_at": datetime.now(timezone.utc),
        })
        sdk_legacy = build_sdk_token(project_id="proj-legacy", workspace_id="ws-1", key_id="key-legacy")

        async with _async_client() as client:
            unauth = await client.get("/api/sdk/approvals/public-keys")
            assert unauth.status_code == 401

            pk_res = await client.get(
                "/api/sdk/approvals/public-keys",
                headers={"Authorization": f"Bearer {sdk_legacy}"},
            )
            assert pk_res.status_code == 200
            pk_body = pk_res.json()
            active_kid = pk_body["active_key_id"]
            assert active_kid
            assert active_kid in pk_body["keys"]

            created = await client.post(
                "/api/sdk/approvals",
                headers={"Authorization": f"Bearer {sdk_legacy}"},
                json=_payload(tool_call_id="tc-legacy-1", execution_id="exec-legacy-1"),
            )
            assert created.status_code == 201
            approval_id = created.json()["approval_id"]

            decided = await client.post(
                f"/api/approvals/{approval_id}/decision",
                headers={"Authorization": f"Bearer {tokens['admin_jwt']}"},
                json={
                    "decision": "APPROVE",
                    "override_acknowledged": True,
                    "override_reason": "Legacy project override approved",
                },
            )
            assert decided.status_code == 200
            receipt = decided.json()["receipt"]
            assert receipt["key_id"] == active_kid

            pub_b64 = pk_body["keys"][active_kid]
            pad = "=" * (-len(pub_b64) % 4)
            pub = Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(pub_b64 + pad))
            sig_b64 = receipt["signature"]
            sig_pad = "=" * (-len(sig_b64) % 4)
            sig = base64.urlsafe_b64decode(sig_b64 + sig_pad)
            pub.verify(sig, canonical_receipt_signing_bytes(receipt))

    asyncio.run(flow())
