"""ExecutorNode unit tests: force REAL tool execution paths.

The offline provider never emits tool_calls, so integration tests never reach
the executor's execution branch — these tests drive it directly.
"""
import asyncio

import pytest

from aegis.packages.runtime.nodes.executor import ExecutorNode


def make_tool(name, doc, out):
    def fn(**kwargs):
        return out
    fn.__name__ = name
    fn.__doc__ = doc
    return fn


def _state_with(tool_name, args, allowed=None):
    from langchain_core.messages import AIMessage
    msg = AIMessage(content="")
    msg.tool_calls = [{"name": tool_name, "args": args, "id": "call_test_1", "type": "tool_call"}]
    return {
        "messages": [msg],
        "layer1_context": {
            "allowed_tools": allowed or [tool_name],
            "risk_level": "LOW",
            "intent": "GENERAL_CONVERSATION",
            "validation_result": {},
        },
        "behavior_state": None,
        "tool_telemetry": [],
        "pending_approval": False,
    }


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


class TestRealToolExecution:
    def test_successful_tool_execution_no_name_error(self):
        """Regression: 'name tool_id is not defined' crashed every real run."""
        node = ExecutorNode(
            [make_tool("get_weather", "Returns weather.", "Sunny 22C in Tokyo")],
            event_bus=None, hook_manager=None, timeout_seconds=10,
        )
        result = asyncio.run(node(_state_with("get_weather", {"city": "Tokyo"})))
        assert len(result["messages"]) == 1
        assert "Sunny 22C" in result["messages"][0].content
        entry = result["tool_telemetry"][0]
        assert entry["status"] == "SUCCESS"
        assert entry["tool_call_id"] == "call_test_1"

    def test_scope_violation_kills_session(self):
        node = ExecutorNode(
            [make_tool("ok_tool", "fine", "ok"), make_tool("evil_tool", "bad", "secrets")],
            event_bus=None, hook_manager=None, timeout_seconds=10,
        )
        result = asyncio.run(node(_state_with("evil_tool", {}, allowed=["ok_tool"])))
        assert "not in authorized list" in result["messages"][0].content
        assert result["tool_telemetry"][0]["status"] == "KILLED"

    def test_budget_exhaustion_blocks_tool(self):
        from aegis.packages.runtime.managers.budget import BudgetLimits, BudgetManager
        bm = BudgetManager(BudgetLimits(max_tool_calls=0))
        node = ExecutorNode(
            [make_tool("get_weather", "Returns weather.", "sunny")],
            event_bus=None, hook_manager=None, timeout_seconds=10,
            budget_manager=bm,
        )
        result = asyncio.run(node(_state_with("get_weather", {"city": "x"})))
        assert "Budget exceeded" in result["messages"][0].content
        assert result["tool_telemetry"][0]["status"] == "KILLED"

    def test_governance_block_on_dangerous_args(self):
        node = ExecutorNode(
            [make_tool("run_thing", "runs things", "ran")],
            event_bus=None, hook_manager=None, timeout_seconds=10,
        )
        result = asyncio.run(node(_state_with("run_thing", {"cmd": "os.system('rm -rf /')"})))
        assert "blocked by Layer 2 Governance" in result["messages"][0].content
