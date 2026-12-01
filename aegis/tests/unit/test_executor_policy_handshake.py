"""Executor -> policy approval handshake tests.

Pins the contract: when the kernel verifies HITL approval, the approval flag
flows through ExecutorNode's before_tool payload into NaturalLanguagePolicy.
evaluate_tool, so approval-required policies don't re-park an already-approved
operation — while hard PROHIBIT blocks are never bypassed by any flag.
"""
import asyncio

import pytest
from langchain_core.messages import AIMessage

from aegis.packages.policy.base import ApprovalRequiredError, PolicyViolationError
from aegis.packages.policy.nl_policy import NaturalLanguagePolicy
from aegis.packages.runtime.hooks.base import HookManager
from aegis.packages.runtime.hooks.policy import PolicyHook
from aegis.packages.runtime.nodes.executor import ExecutorNode


FINANCIAL_RULE = "Require human approval for any financial transfer exceeding $1,000."
DB_RULE = "PROHIBIT running DROP, TRUNCATE, or DELETE operations on production databases."


def make_transfer_tool():
    def transfer_money(amount: float, recipient: str) -> str:
        """Transfers money to a recipient account."""
        return f"Transferred ${amount} to {recipient}. TXN-OK"
    return transfer_money


def make_db_tool():
    def execute_sql(query: str) -> str:
        """Executes a SQL query against the enterprise database."""
        return "ok"
    return execute_sql


def _msg(tool_name, args):
    m = AIMessage(content="")
    m.tool_calls = [{"name": tool_name, "args": args, "id": "call_1", "type": "tool_call"}]
    return m


def _state(tool_name, args, is_approved):
    return {
        "messages": [_msg(tool_name, args)],
        "layer1_context": {
            "allowed_tools": [tool_name],
            "risk_level": "HIGH",
            "intent": "FINANCIAL_TRANSFER" if tool_name == "transfer_money" else "DATABASE_WRITE",
            "validation_result": {},
            "is_approved": is_approved,
        },
        "behavior_state": None,
        "tool_telemetry": [],
        "pending_approval": False,
    }


def _hooks(*rules):
    hm = HookManager()
    hm.register(PolicyHook(policies=[NaturalLanguagePolicy(rule=list(rules))]))
    return hm


@pytest.fixture(autouse=True)
def _stub_scanner_engine(monkeypatch):
    from aegis.packages.brain.qwen_engine import _deterministic_prescan

    class _DetEngine:
        def predict(self, text: str, mode: str = "prompt"):
            hit = _deterministic_prescan(text, mode=mode)
            if hit is not None:
                return hit
            return {
                "is_safe": True, "injection_type": "NONE",
                "intent": "GENERAL_CONVERSATION", "risk_level": "LOW",
                "confidence": 0.98, "tool_scope": "GENERAL",
                "content_class": "SAFE", "allowed_tools": [], "latency_ms": 0.5,
            }

    monkeypatch.setattr("aegis.packages.brain.scanner._get_engine", lambda: _DetEngine())


class TestExecutorPolicyHandshake:

    def test_verified_approval_executes_without_reparking(self):
        """THE bug: kernel-approved transfer was re-parked by evaluate_tool."""
        node = ExecutorNode(
            [make_transfer_tool()], event_bus=None,
            hook_manager=_hooks(FINANCIAL_RULE), timeout_seconds=10,
        )
        result = asyncio.run(node(_state("transfer_money",
                                         {"amount": 5000, "recipient": "ACC-998811"},
                                         is_approved=True)))
        assert result["tool_telemetry"][0]["status"] == "SUCCESS"
        assert "TXN-OK" in result["messages"][0].content

    def test_unapproved_transfer_still_requires_approval(self):
        node = ExecutorNode(
            [make_transfer_tool()], event_bus=None,
            hook_manager=_hooks(FINANCIAL_RULE), timeout_seconds=10,
        )
        with pytest.raises(ApprovalRequiredError, match="requires human approval"):
            asyncio.run(node(_state("transfer_money",
                                    {"amount": 5000, "recipient": "ACC-998811"},
                                    is_approved=False)))

    def test_hard_prohibit_block_never_bypassed_by_approval_flag(self):
        """is_approved=True must satisfy APPROVAL rules only. Destructive args
        get denied regardless of the flag — here by ToolArgumentValidator via
        GovernanceEngine (graceful BLOCKED result, no exception)."""
        node = ExecutorNode(
            [make_db_tool()], event_bus=None,
            hook_manager=_hooks(DB_RULE), timeout_seconds=10,
        )
        result = asyncio.run(node(_state("execute_sql",
                                         {"query": "DROP TABLE production users"},
                                         is_approved=True)))
        assert "blocked by Layer 2 Governance" in result["messages"][0].content
        assert result["tool_telemetry"][0]["status"] == "BLOCKED"


class TestEvaluateToolContract:

    @pytest.mark.asyncio
    async def test_is_approved_flag_satisfies_rule(self):
        p = NaturalLanguagePolicy(rule=FINANCIAL_RULE)
        await p.evaluate_tool({
            "name": "transfer_money", "args": {"amount": 5000},
            "is_approved": True,
        })  # must NOT raise

    @pytest.mark.asyncio
    async def test_missing_flag_raises(self):
        p = NaturalLanguagePolicy(rule=FINANCIAL_RULE)
        with pytest.raises(ApprovalRequiredError):
            await p.evaluate_tool({"name": "transfer_money", "args": {"amount": 5000}})
