"""Unit/integration tests: session budget manager + kernel enforcement."""
import asyncio

import pytest

from aegis.tests.unit.test_mocks import make_mock_approval_client
from aegis.packages.runtime.managers.budget import (
    BudgetExceededError,
    BudgetLimits,
    BudgetManager,
)


class TestBudgetManager:
    def test_no_limits_never_violates(self):
        bm = BudgetManager(BudgetLimits())
        assert bm.reserve_execution("s") is None
        assert bm.reserve_tool_call("s") is None
        assert bm.add_tokens("s", 999_999) is None

    def test_tool_call_limit(self):
        bm = BudgetManager(BudgetLimits(max_tool_calls=2))
        assert bm.reserve_tool_call("s") is None
        assert bm.reserve_tool_call("s") is None
        assert bm.reserve_tool_call("s") is not None  # third exceeds

    def test_token_limit(self):
        bm = BudgetManager(BudgetLimits(max_total_tokens=100))
        assert bm.add_tokens("s", 60) is None
        assert bm.add_tokens("s", 30) is None
        assert bm.add_tokens("s", 50) is not None

    def test_sessions_are_isolated(self):
        bm = BudgetManager(BudgetLimits(max_tool_calls=1))
        assert bm.reserve_tool_call("a") is None
        assert bm.reserve_tool_call("a") is not None
        assert bm.reserve_tool_call("b") is None

    def test_reset_clears(self):
        bm = BudgetManager(BudgetLimits(max_tool_calls=1))
        bm.reserve_tool_call("s")
        bm.reset("s")
        assert bm.reserve_tool_call("s") is None

    def test_window_rollover(self):
        import time
        bm = BudgetManager(BudgetLimits(max_tool_calls=1, window_seconds=0.05))
        assert bm.reserve_tool_call("s") is None
        assert bm.reserve_tool_call("s") is not None
        time.sleep(0.08)
        assert bm.reserve_tool_call("s") is None  # fresh window


class TestKernelBudgetEnforcement:
    @pytest.fixture(autouse=True)
    def _stub_brain(self, monkeypatch):
        class _SafeBrain:
            def ensure_ready(self, **kwargs):
                return self

            def predict(self, text: str, mode: str = "prompt"):
                return {
                    "is_safe": True, "injection_type": "NONE",
                    "intent": "GENERAL_CONVERSATION", "risk_level": "LOW",
                    "confidence": 0.99, "tool_scope": "GENERAL",
                    "content_class": "SAFE", "allowed_tools": [], "latency_ms": 0.5,
                }

        b = _SafeBrain()
        monkeypatch.setattr("aegis.packages.brain.engine.MicroBrainEngine", lambda *a, **kw: b)
        monkeypatch.setattr("aegis.packages.layers.layer1.stages.request_analyzer._get_microbrain", lambda: b)
        monkeypatch.setattr("aegis.packages.brain.scanner._get_engine", lambda: b)

    def _run(self, coro):
        return asyncio.run(coro)

    def test_with_budget_blocks_after_limit(self):
        from aegis import Aegis, LocalSecurityGatewayProvider
        from aegis.packages.policy.base import PolicyViolationError

        def get_weather(city: str) -> str:
            """Returns the current weather in a given city."""
            return "sunny"

        async def flow():
            agent = (
                Aegis("budget-test")
                .with_provider(LocalSecurityGatewayProvider())
                .with_tools([get_weather])
                .with_budget(max_executions=1)
                .with_hitl("dashboard", client=make_mock_approval_client())
            )
            async with agent:
                await agent.run("What is two plus two?")          # execution #1
                return await agent.run("Tell me about Paris")     # execution #2 -> denied

        # Second execution exceeds max_executions=1 -> fail-closed denial.
        with pytest.raises(PolicyViolationError, match="budget"):
            self._run(flow())
