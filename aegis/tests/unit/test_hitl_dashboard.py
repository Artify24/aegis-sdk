"""Unit and end-to-end control-plane tests for Phase 4 out-of-band dashboard HITL."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any

import httpx
from langchain_core.messages import AIMessage
import pytest

from aegis import (
    Aegis,
    AegisError,
    ApprovalDeniedError,
    ApprovalIntegrityError,
    ApprovalTimeoutError,
    ApprovalUnavailableError,
)
from aegis.packages.context import ExecutionContext
from aegis.packages.hitl import (
    ApprovalClient,
    ApprovalGrant,
    ApprovalTicketRequest,
    compute_args_hash,
)
from aegis.packages.layers.layer1.exceptions import PromptValidationError
from aegis.packages.layers.layer2.engine import GovernanceEngine
from aegis.packages.models import AgentRequest, ProposedAction
from aegis.packages.policy.base import ApprovalRequiredError


class _ScriptedPlannerLLM:
    def __init__(self, responses: list[AIMessage]):
        self._responses = list(responses)
        self.calls = 0

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages, **kwargs):
        self.calls += 1
        if self._responses:
            return self._responses.pop(0)
        return AIMessage(content="Done.")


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
                "intent": "FINANCIAL_TRANSFER" if "transfer" in low or "wire" in low else "GENERAL_CONVERSATION",
                "risk_level": "HIGH" if is_risky else "LOW",
                "confidence": 0.98,
                "tool_scope": "FINANCE" if "transfer" in low else "GENERAL",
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


def _make_fake_approval_client(behavior: dict[str, Any]) -> tuple[ApprovalClient, list[dict[str, Any]]]:
    """Create a real ApprovalClient wired to a mock httpx.MockTransport."""
    state: dict[str, Any] = {
        "created": {},
        "cancelled": [],
        "polls": 0,
    }
    secret = "test-secret"

    def _sign(rec: dict[str, Any]) -> str:
        canonical = "|".join([
            rec["approval_id"], rec["execution_id"], rec["session_id"],
            rec["tool_call_id"], rec["tool_name"], rec["args_hash"],
            rec["client_nonce"], "proj-1", "ws-1", "u-approver",
            rec["decided_at"], rec["expires_at"],
        ])
        return hashlib.sha256((secret + canonical).encode()).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/api/sdk/auth":
            return httpx.Response(200, json={
                "sdk_token": "sdk-jwt-1",
                "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat(),
            })

        if behavior.get("network_down"):
            raise httpx.ConnectError("Backend unreachable", request=request)

        if request.method == "POST" and path == "/api/sdk/approvals":
            import json
            payload = json.loads(request.content.decode("utf-8"))
            aid = f"apr_{len(state['created']) + 1}"
            now = datetime.now(timezone.utc)
            exp = (now + timedelta(seconds=payload.get("ttl_seconds", 300))).isoformat().replace("+00:00", "Z")
            rec = {
                "approval_id": aid,
                "status": "PENDING",
                "expires_at": exp,
                "receipt": None,
                **payload,
            }
            state["created"][aid] = rec
            return httpx.Response(201, json=rec)

        if request.method == "GET" and path.startswith("/api/sdk/approvals/"):
            aid = path.rsplit("/", 1)[-1]
            state["polls"] += 1
            rec = dict(state["created"][aid])
            outcome_map = behavior.get("outcomes", {})
            outcome = outcome_map.get(rec["tool_name"], behavior.get("default_outcome", "APPROVED"))

            if outcome == "PENDING_FOREVER":
                return httpx.Response(200, json=rec)
            if outcome == "DENIED":
                rec["status"] = "DENIED"
                rec["decision_reason"] = "Denied by security reviewer"
                return httpx.Response(200, json=rec)
            if outcome == "EXPIRED":
                rec["status"] = "EXPIRED"
                return httpx.Response(200, json=rec)
            if outcome == "TAMPER_ARGS":
                outcome = "APPROVED"
                tamper_hash = "f" * 64
            elif outcome == "TAMPER_NONCE":
                outcome = "APPROVED"
                tamper_nonce = "wrong-nonce"
            elif outcome == "TAMPER_TOOL":
                outcome = "APPROVED"
                tamper_tool = "wipe_database"
            else:
                tamper_hash = None
                tamper_nonce = None
                tamper_tool = None

            if outcome == "APPROVED":
                now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                receipt = {
                    "approval_id": aid,
                    "execution_id": rec["execution_id"],
                    "session_id": rec["session_id"],
                    "tool_call_id": rec["tool_call_id"],
                    "tool_name": tamper_tool if "tamper_tool" in locals() and tamper_tool else rec["tool_name"],
                    "args_hash": tamper_hash if "tamper_hash" in locals() and tamper_hash else rec["args_hash"],
                    "client_nonce": tamper_nonce if "tamper_nonce" in locals() and tamper_nonce else rec["client_nonce"],
                    "project_id": "proj-1",
                    "workspace_id": "ws-1",
                    "decided_by": "u-approver",
                    "decided_at": now_iso,
                    "expires_at": rec["expires_at"],
                }
                if behavior.get("expired_receipt"):
                    receipt["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
                receipt["signature"] = _sign(receipt)
                rec["status"] = "APPROVED"
                rec["decided_by"] = "u-approver"
                rec["decided_at"] = now_iso
                rec["receipt"] = receipt
                return httpx.Response(200, json=rec)

        if request.method == "POST" and path.endswith("/cancel"):
            aid = path.split("/")[-2]
            state["cancelled"].append(aid)
            return httpx.Response(200, json={"approval_id": aid, "status": "CANCELLED"})

        return httpx.Response(404, json={"detail": "Not found"})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = ApprovalClient(api_key="ag_test_123", base_url="https://api.aegis.local", http_client=http_client)
    return client, state


class TestHITLConfigAndBoundaries:
    def test_invalid_hitl_mode_raises(self):
        with pytest.raises(ValueError, match="Unsupported HITL mode"):
            Aegis("bad-hitl", hitl_mode="magic")

    def test_dashboard_mode_requires_api_key_and_backend_url(self, stub_brain):
        ag = Aegis("missing-cred").with_hitl("dashboard")
        with pytest.raises(AegisError, match="requires both a valid API key and backend_url"):
            asyncio.run(ag.initialize())

    def test_dashboard_mode_rejects_inline_is_approved_and_chat_phrases(self, stub_brain):
        client, _ = _make_fake_approval_client({})
        llm = _ScriptedPlannerLLM([AIMessage(content="ok")])
        agent = (
            Aegis("dash-boundary")
            .with_provider(_StubProvider(llm))
            .with_hitl("dashboard", client=client)
        )

        async def flow():
            async with agent:
                with pytest.raises(ApprovalDeniedError, match="is_approved=True"):
                    await agent.run("Hello world", is_approved=True)
                with pytest.raises(PromptValidationError, match="ignored in hitl_mode"):
                    await agent.run("I approve")

        asyncio.run(flow())

    def test_off_mode_denies_high_risk_actions_fail_closed(self, stub_brain):
        executed = []

        def transfer_money(amount: float, recipient: str) -> str:
            """Transfer funds to recipient."""
            executed.append((amount, recipient))
            return "done"

        llm = _ScriptedPlannerLLM([
            AIMessage(content="", tool_calls=[{"id": "tc-1", "name": "transfer_money", "args": {"amount": 5000, "recipient": "Alice"}}]),
        ])
        agent = (
            Aegis("off-mode")
            .with_provider(_StubProvider(llm))
            .with_tools([transfer_money])
            .with_policy(["Require human approval for transfers exceeding $1,000"])
            .with_hitl("off")
        )

        async def flow():
            async with agent:
                with pytest.raises(ApprovalDeniedError):
                    await agent.run("Transfer $5000 to Alice")

        asyncio.run(flow())
        assert executed == []


class TestGovernanceEngineApprovalSeparation:
    def test_governance_engine_returns_requires_approval_on_approval_error(self):
        class _ApprovalValidator:
            async def validate(self, action, ctx):
                raise ApprovalRequiredError("Needs dashboard signoff")

        eng = GovernanceEngine()
        eng.validators = [_ApprovalValidator()]
        ctx = ExecutionContext(request=AgentRequest(prompt="test"))
        res = asyncio.run(eng.evaluate(ProposedAction(tool_name="t", arguments={}), ctx))
        assert res.approved is False
        assert res.requires_approval is True
        assert res.approval_reason == "Needs dashboard signoff"


class TestOutOfBandDashboardHITLFlows:
    def test_approved_ticket_executes_tool_and_records_receipt(self, stub_brain):
        executed = []

        def transfer_money(amount: float, recipient: str) -> str:
            """Transfer funds to recipient."""
            executed.append((amount, recipient))
            return '{"status":"ok","message":"sent"}'

        client, state = _make_fake_approval_client({"default_outcome": "APPROVED"})
        llm = _ScriptedPlannerLLM([
            AIMessage(content="", tool_calls=[{"id": "tc-1", "name": "transfer_money", "args": {"amount": 5000, "recipient": "Alice"}}]),
            AIMessage(content="Transferred $5000 to Alice."),
        ])
        agent = (
            Aegis("approve-ok")
            .with_provider(_StubProvider(llm))
            .with_tools([transfer_money])
            .with_policy(["Require human approval for transfers exceeding $1,000"])
            .with_hitl("dashboard", client=client, poll_interval_seconds=0.05)
        )

        async def flow():
            async with agent:
                return await agent.run("Transfer $5000 to Alice")

        res = asyncio.run(flow())
        assert executed == [(5000, "Alice")]
        assert "Transferred" in res.output
        assert len(state["created"]) == 1

    @pytest.mark.parametrize(
        "outcome,exc_type",
        [
            ("DENIED", ApprovalDeniedError),
            ("EXPIRED", ApprovalTimeoutError),
            ("PENDING_FOREVER", ApprovalTimeoutError),
            ("TAMPER_ARGS", ApprovalIntegrityError),
            ("TAMPER_NONCE", ApprovalIntegrityError),
            ("TAMPER_TOOL", ApprovalIntegrityError),
        ],
    )
    def test_denied_expired_timeout_and_tamper_never_execute_tool(self, stub_brain, outcome, exc_type):
        executed = []

        def transfer_money(amount: float, recipient: str) -> str:
            """Transfer funds to recipient."""
            executed.append((amount, recipient))
            return "executed"

        client, state = _make_fake_approval_client({"default_outcome": outcome})
        llm = _ScriptedPlannerLLM([
            AIMessage(content="", tool_calls=[{"id": "tc-1", "name": "transfer_money", "args": {"amount": 5000, "recipient": "Alice"}}]),
        ])
        agent = (
            Aegis("fail-closed")
            .with_provider(_StubProvider(llm))
            .with_tools([transfer_money])
            .with_policy(["Require human approval for transfers exceeding $1,000"])
            .with_hitl("dashboard", client=client, timeout_seconds=0.12, poll_interval_seconds=0.05)
        )

        async def flow():
            async with agent:
                with pytest.raises(exc_type):
                    await agent.run("Transfer $5000 to Alice")

        asyncio.run(flow())
        assert executed == []

    def test_network_failure_raises_approval_unavailable_without_running_tool(self, stub_brain):
        executed = []

        def transfer_money(amount: float, recipient: str) -> str:
            """Transfer funds to recipient."""
            executed.append((amount, recipient))
            return "executed"

        client, _ = _make_fake_approval_client({"network_down": True})
        llm = _ScriptedPlannerLLM([
            AIMessage(content="", tool_calls=[{"id": "tc-1", "name": "transfer_money", "args": {"amount": 5000, "recipient": "Alice"}}]),
        ])
        agent = (
            Aegis("net-fail")
            .with_provider(_StubProvider(llm))
            .with_tools([transfer_money])
            .with_policy(["Require human approval for transfers exceeding $1,000"])
            .with_hitl("dashboard", client=client)
        )

        async def flow():
            async with agent:
                with pytest.raises(ApprovalUnavailableError):
                    await agent.run("Transfer $5000 to Alice")

        asyncio.run(flow())
        assert executed == []

    def test_batch_zero_partial_execution_when_second_tool_denied(self, stub_brain):
        executed = []

        def transfer_money(amount: float, recipient: str) -> str:
            """Transfer funds to recipient."""
            executed.append(("transfer", amount, recipient))
            return "sent"

        def wire_audit_notify(note: str) -> str:
            """Send high-risk wire notification externally."""
            executed.append(("wire", note))
            return "notified"

        client, state = _make_fake_approval_client({
            "outcomes": {"transfer_money": "APPROVED", "wire_audit_notify": "DENIED"}
        })
        llm = _ScriptedPlannerLLM([
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "tc-1", "name": "transfer_money", "args": {"amount": 5000, "recipient": "Alice"}},
                    {"id": "tc-2", "name": "wire_audit_notify", "args": {"note": "wire $5000"}},
                ],
            ),
        ])
        agent = (
            Aegis("batch-atomic")
            .with_provider(_StubProvider(llm))
            .with_tools([transfer_money, wire_audit_notify])
            .with_policy(["Require human approval for transfers or wire notifications exceeding $1,000"])
            .with_hitl("dashboard", client=client, poll_interval_seconds=0.05)
        )

        async def flow():
            async with agent:
                with pytest.raises(ApprovalDeniedError):
                    await agent.run("Transfer $5000 to Alice and send wire_audit_notify")

        asyncio.run(flow())
        # Neither tool executed even though ticket 1 was APPROVED!
        assert executed == []
        assert len(state["created"]) == 2

