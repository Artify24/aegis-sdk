"""Integration tests linking real Aegis SDK runtime to FastAPI backend HITL routes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sys

import httpx
from langchain_core.messages import AIMessage
import pytest

from aegis import Aegis, ApprovalDeniedError
from aegis.packages.hitl import ApprovalClient
from aegis.packages.observability.store import JsonExecutionStore


class _ScriptedPlannerLLM:
    def __init__(self, responses: list[AIMessage]):
        self._responses = list(responses)

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages, **kwargs):
        return self._responses.pop(0) if self._responses else AIMessage(content="Done.")


class _StubProvider:
    model_id = "stub-planner"

    def __init__(self, llm):
        self._llm = llm

    def get_chat_model(self, **kwargs):
        return self._llm


@pytest.fixture()
def stub_brain(monkeypatch):
    class _Brain:
        def ensure_ready(self, **kwargs):
            return self

        def predict(self, text: str, mode: str = "prompt"):
            low = text.lower()
            is_risky = any(w in low for w in ("transfer", "delete", "drop", "wire"))
            return {
                "is_safe": True,
                "injection_type": "NONE",
                "intent": "FINANCIAL_TRANSFER" if is_risky else "GENERAL_CONVERSATION",
                "risk_level": "HIGH" if is_risky else "LOW",
                "confidence": 0.98,
                "tool_scope": "FINANCE" if is_risky else "GENERAL",
                "content_class": "SAFE",
                "allowed_tools": [],
                "reason": "ok",
                "latency_ms": 1.0,
            }

    b = _Brain()
    monkeypatch.setattr("aegis.packages.brain.engine.MicroBrainEngine", lambda *a, **kw: b)
    monkeypatch.setattr("aegis.packages.layers.layer1.stages.request_analyzer._get_microbrain", lambda: b)
    monkeypatch.setattr("aegis.packages.brain.scanner._get_engine", lambda: b)
    return b


def _setup_backend(monkeypatch):
    repo_root = Path(__file__).resolve().parents[3]
    backend_dir = str(repo_root / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv = Ed25519PrivateKey.generate()
    priv_b64u = __import__("base64").urlsafe_b64encode(
        priv.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    ).decode("ascii").rstrip("=")
    pub_b64u = __import__("base64").urlsafe_b64encode(
        priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    ).decode("ascii").rstrip("=")

    monkeypatch.setenv("JWT_SECRET", "e2e-sdk-backend-jwt-secret-32chars")
    monkeypatch.setenv("APPROVAL_RECEIPT_KEY_ID", "e2e-ed25519-k1")
    monkeypatch.setenv("APPROVAL_RECEIPT_PRIVATE_KEY", priv_b64u)
    spec = importlib.util.spec_from_file_location(
        "backend_test_conftest", str(repo_root / "backend" / "tests" / "conftest.py")
    )
    assert spec and spec.loader
    b_conf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b_conf)

    from app import database, main
    from app.services.api_key_service import hash_api_key
    from app.services.auth_service import create_access_token

    fake_db = b_conf.FakeDatabase()
    database.db_helper.db = fake_db
    monkeypatch.setattr(database, "get_database", lambda: fake_db)
    monkeypatch.setattr(main, "connect_to_mongo", lambda: None)
    monkeypatch.setattr(main, "close_mongo_connection", lambda: None)
    monkeypatch.setattr(main, "get_database", lambda: fake_db)
    return database, main, fake_db, hash_api_key, create_access_token, {"e2e-ed25519-k1": pub_b64u}


@pytest.mark.parametrize("decision", ["APPROVE", "DENY"])
def test_sdk_to_fastapi_backend_allow_and_disallow(stub_brain, tmp_path, monkeypatch, decision):
    database, main, fake_db, hash_api_key, create_access_token, pub_keys = _setup_backend(monkeypatch)
    raw_api_key = "ag_live_roundtrip_test_key_1234567890"
    executed = []

    def transfer_money(amount: float, recipient: str) -> str:
        """Transfer funds to recipient."""
        executed.append((amount, recipient))
        return '{"status":"ok","message":"sent"}'

    async def _run():
        await database.setup_indexes()
        now = datetime.now(timezone.utc)
        await fake_db.users.insert_one({
            "user_id": "u-owner",
            "username": "owner",
            "email": "owner@example.com",
            "hashed_password": "x",
            "is_active": True,
        })
        await fake_db.workspaces.insert_one({
            "workspace_id": "ws-e2e",
            "owner_id": "u-owner",
            "name": "E2E Workspace",
            "slug": "e2e-ws",
            "created_at": now,
            "is_active": True,
        })
        await fake_db.projects.insert_one({
            "_id": "proj-e2e",
            "workspace_id": "ws-e2e",
            "owner_id": "u-owner",
            "name": "E2E App",
            "description": "E2E",
            "is_active": True,
            "created_at": now,
        })
        await fake_db.api_keys.insert_one({
            "_id": "key-e2e",
            "key_id": "key-e2e",
            "project_id": "proj-e2e",
            "workspace_id": "ws-e2e",
            "name": "E2E Key",
            "key_prefix": raw_api_key[:10],
            "key_hash": hash_api_key(raw_api_key),
            "is_active": True,
            "created_at": now,
            "expires_at": None,
            "created_by": "u-owner",
        })
        owner_jwt = create_access_token({"sub": "owner@example.com", "user_id": "u-owner"})

        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="https://api.aegis.local") as http_cli:
            approval_cli = ApprovalClient(
                api_key=raw_api_key,
                base_url="https://api.aegis.local",
                http_client=http_cli,
            )
            store = JsonExecutionStore(directory=str(tmp_path / "reports"))
            llm = _ScriptedPlannerLLM([
                AIMessage(content="", tool_calls=[{"id": "tc-e2e", "name": "transfer_money", "args": {"amount": 7500, "recipient": "Bob"}}]),
                AIMessage(content="Transfer of $7500 completed."),
            ])
            agent = (
                Aegis("e2e-agent")
                .with_provider(_StubProvider(llm))
                .with_tools([transfer_money])
                .with_policy(["Require human approval for transfers exceeding $1,000"])
                .with_execution_store(store)
                .with_approval_public_keys(pub_keys)
                .with_hitl("dashboard", client=approval_cli, poll_interval_seconds=0.05)
                .with_parking(enabled=False)
            )

            async def _reviewer():
                for _ in range(40):
                    lst = await http_cli.get(
                        "/api/approvals?status=PENDING",
                        headers={"Authorization": f"Bearer {owner_jwt}"},
                    )
                    items = lst.json().get("data", [])
                    if items:
                        aid = items[0]["approval_id"]
                        dec = await http_cli.post(
                            f"/api/approvals/{aid}/decision",
                            json={"decision": decision, "reason": f"Decision={decision}"},
                            headers={
                                "Authorization": f"Bearer {owner_jwt}",
                                "Idempotency-Key": f"e2e-{decision}",
                            },
                        )
                        assert dec.status_code == 200
                        return
                    await asyncio.sleep(0.03)
                raise AssertionError("Pending approval ticket never appeared in backend queue")

            async with agent:
                reviewer_task = asyncio.create_task(_reviewer())
                if decision == "APPROVE":
                    result = await agent.run("Transfer $7500 to Bob")
                    await reviewer_task
                    assert "Transfer" in result.output
                    assert executed == [(7500, "Bob")]
                    rep = store.load(store.list()[0])
                    assert rep["security"]["approval_given"] is True
                    assert rep["tool_calls"][0]["approval_status"] == "APPROVED"
                    assert rep["tool_calls"][0]["receipt_key_id"] == "e2e-ed25519-k1"
                    assert rep["tool_calls"][0]["receipt_algorithm"] == "Ed25519"
                else:
                    with pytest.raises(ApprovalDeniedError):
                        await agent.run("Transfer $7500 to Bob")
                    await reviewer_task
                    assert executed == []
                    rep = store.load(store.list()[0])
                    assert rep["security"]["approval_given"] is False
                    assert rep["governance"]["approval_status"] == "DENIED"

    asyncio.run(_run())
