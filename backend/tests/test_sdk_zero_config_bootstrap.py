"""Tests for single-API-key zero-config SDK bootstrap endpoints."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx

from app.database import setup_indexes
from app.main import app
from app.services.api_key_service import hash_api_key


def _async_client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def test_sdk_auth_and_bootstrap_return_keys_policies_override_and_ledger_key(fake_db):
    now = datetime.now(timezone.utc)
    raw_key = "agk_live_zeroconfig_123456"

    async def flow():
        await setup_indexes()
        await fake_db.workspaces.insert_one({
            "workspace_id": "ws-zc",
            "owner_id": "u-zc",
            "name": "ZeroConfig WS",
            "slug": "zc-ws",
            "is_active": True,
            "created_at": now,
        })
        await fake_db.projects.insert_one({
            "_id": "proj-zc",
            "workspace_id": "ws-zc",
            "owner_id": "u-zc",
            "name": "ZeroConfig Project",
            "description": "Test",
            "security_override_enabled": False,
            "is_active": True,
            "created_at": now,
        })
        await fake_db.api_keys.insert_one({
            "_id": "key-zc",
            "key_id": "key-zc",
            "project_id": "proj-zc",
            "workspace_id": "ws-zc",
            "name": "Default",
            "key_prefix": raw_key[:10],
            "key_hash": hash_api_key(raw_key),
            "is_active": True,
            "created_at": now,
        })
        await fake_db.policies.insert_one({
            "_id": "pol-enabled",
            "workspace_id": "ws-zc",
            "name": "No Prod Drops",
            "scope": "global",
            "description": "Never drop production database tables.",
            "enabled": True,
        })
        await fake_db.policies.insert_one({
            "_id": "pol-disabled",
            "workspace_id": "ws-zc",
            "name": "Disabled Rule",
            "scope": "global",
            "description": "Should not appear.",
            "enabled": False,
        })

        async with _async_client() as client:
            r_auth = await client.post(
                "/api/sdk/auth",
                headers={"Authorization": f"Bearer {raw_key}"},
            )
            assert r_auth.status_code == 200
            data = r_auth.json()
            assert data["project_id"] == "proj-zc"
            assert data["security_override_enabled"] is False
            assert data["park_ledger_key"] and len(data["park_ledger_key"]) == 64
            assert isinstance(data["approval_public_keys"], dict) and data["approval_public_keys"]
            assert len(data["policies"]) == 1
            assert data["policies"][0]["name"] == "No Prod Drops"

            sdk_tok = data["sdk_token"]
            r_boot = await client.get(
                "/api/sdk/bootstrap",
                headers={"Authorization": f"Bearer {sdk_tok}"},
            )
            assert r_boot.status_code == 200
            boot = r_boot.json()
            assert boot["park_ledger_key"] == data["park_ledger_key"]
            assert boot["approval_public_keys"] == data["approval_public_keys"]
            assert boot["policies"] == data["policies"]

    asyncio.run(flow())
