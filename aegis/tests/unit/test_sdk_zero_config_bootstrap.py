"""Tests for single-API-key zero-config SDK bootstrap in Aegis.initialize()."""

from __future__ import annotations

import asyncio
import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx
from langchain_core.messages import AIMessage

from aegis import Aegis
from aegis.packages.hitl.client import ApprovalClient
from aegis.packages.hitl.parked import FileParkedLedger


class _Brain:
    def ensure_ready(self, **kwargs):
        return self

    def predict(self, text: str, mode: str = "prompt"):
        return {
            "is_safe": True,
            "injection_type": "NONE",
            "intent": "GENERAL_CONVERSATION",
            "risk_level": "LOW",
            "confidence": 0.99,
            "tool_scope": "GENERAL",
            "content_class": "SAFE",
            "allowed_tools": [],
            "reason": "ok",
            "latency_ms": 0.1,
        }


class _DummyLLM:
    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages, **kwargs):
        return AIMessage(content="ok")


class _Prov:
    model_id = "gpt-4o-mini"

    def get_chat_model(self, **kwargs):
        return _DummyLLM()


def test_aegis_bootstraps_keys_ledger_override_and_policies_from_api_key(tmp_path, monkeypatch):
    monkeypatch.delenv("AEGIS_PARK_LEDGER_KEY", raising=False)
    monkeypatch.setenv("AEGIS_PARK_LEDGER_PATH", str(tmp_path / "parked.enc"))
    monkeypatch.setenv("AEGIS_TELEMETRY_ENABLED", "false")

    priv = Ed25519PrivateKey.generate()
    pub_b64u = base64.urlsafe_b64encode(
        priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    ).decode("ascii").rstrip("=")

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sdk/auth":
            assert request.headers.get("Authorization") == "Bearer agk_live_only_key"
            return httpx.Response(
                200,
                json={
                    "sdk_token": "sdk-jwt-1",
                    "project_id": "proj-1",
                    "workspace_id": "ws-1",
                    "approval_public_keys": {"k-boot": pub_b64u},
                    "security_override_enabled": False,
                    "park_ledger_key": "0123456789abcdef" * 4,
                    "policies": [
                        {
                            "id": "pol-1",
                            "name": "Restrict Exports",
                            "scope": "global",
                            "description": "Block exporting customer emails externally.",
                        }
                    ],
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    http_client = httpx.AsyncClient(base_url="https://api.aegis.example", transport=transport)
    approval_client = ApprovalClient(
        api_key="agk_live_only_key",
        base_url="https://api.aegis.example",
        http_client=http_client,
    )

    agent = (
        Aegis("zero-cfg-agent", api_key="agk_live_only_key", hitl_mode="dashboard", approval_public_keys={})
        .with_hitl("dashboard", client=approval_client)
        .with_provider(_Prov())
        .with_brain(_Brain())
    )

    async def flow():
        async with agent:
            assert agent._security_override_enabled is True
            assert isinstance(agent._parked_ledger, FileParkedLedger)
            assert approval_client.approval_public_keys == {"k-boot": pub_b64u}
            assert any(
                "Block exporting customer emails externally" in r
                for r in (agent._runtime._policy_rules or [])
            )
        await http_client.aclose()

    asyncio.run(flow())
