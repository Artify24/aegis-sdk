"""Unit tests: Layer 2 validators — argument patterns, authorization, scope, taint."""
import asyncio

import pytest

from aegis.packages.context import ExecutionContext, Layer1Context
from aegis.packages.models import AgentRequest
from aegis.packages.layers.layer2.validators import (
    ToolArgumentValidator,
    ToolAuthorizationValidator,
    ToolScopeValidator,
    IFCTaintValidator,
)
from aegis.packages.policy.base import PolicyViolationError


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


def make_ctx(prompt="", metadata=None, allowed=None, risk="LOW"):
    ctx = ExecutionContext(
        request=AgentRequest(prompt=prompt, metadata={"allowed_tools": allowed} if allowed else (metadata or {})),
        layer1=Layer1Context(allowed_tools=allowed or [], risk_level=risk),
    )
    return ctx


class TestArgumentValidator:
    @pytest.fixture()
    def validator(self):
        return ToolArgumentValidator()

    @pytest.mark.parametrize("args", [
        {"cmd": "exec(open('x').read())"},
        {"path": "../../etc/passwd"},
        {"q": "DROP TABLE users"},
        {"payload": "<script>alert(1)</script>"},
        {"expr": "__import__('os')"},
        {"shell": "os.system('rm -rf /')"},
    ])
    def test_dangerous_args_blocked(self, validator, args):
        action = type("A", (), {"tool_name": "run_thing", "arguments": args})
        with pytest.raises(PolicyViolationError):
            run(validator.validate(action, make_ctx()))

    @pytest.mark.parametrize("args", [
        {"city": "Tokyo"},
        {"amount": 5000},
        {"table": "users", "query": "SELECT * FROM users WHERE id = 1"},
    ])
    def test_safe_args_pass(self, validator, args):
        action = type("A", (), {"tool_name": "db_tool", "arguments": args})
        run(validator.validate(action, make_ctx()))  # should not raise

    def test_bad_table_identifier_blocked(self, validator):
        action = type("A", (), {"tool_name": "db_tool",
                                "arguments": {"table": "users; DROP TABLE x"}})
        with pytest.raises(PolicyViolationError):
            run(validator.validate(action, make_ctx()))


class TestAuthorizationValidator:
    @pytest.fixture()
    def validator(self):
        return ToolAuthorizationValidator()

    def test_allowed_tool_passes(self, validator):
        action = type("A", (), {"tool_name": "get_weather", "arguments": {}})
        run(validator.validate(action, make_ctx(allowed=["get_weather"])))

    def test_unlisted_tool_denied(self, validator):
        action = type("A", (), {"tool_name": "fetch_private_keys", "arguments": {}})
        with pytest.raises(PolicyViolationError):
            run(validator.validate(action, make_ctx(allowed=["get_weather"])))

    def test_empty_allowlist_denies_everything(self, validator):
        action = type("A", (), {"tool_name": "anything", "arguments": {}})
        with pytest.raises(PolicyViolationError):
            run(validator.validate(action, make_ctx(allowed=[])))


class TestScopeValidator:
    def test_metadata_allowlist_enforced(self):
        v = ToolScopeValidator()
        action = type("A", (), {"tool_name": "t2", "arguments": {}})
        ctx = make_ctx()
        ctx.request.metadata["allowed_tools"] = ["t1"]
        with pytest.raises(PolicyViolationError):
            run(v.validate(action, ctx))


class TestIFCTaint:
    def test_untrusted_to_high_risk_sink_blocked(self):
        from aegis.packages.governance.ifc import IFCContext, TaintLevel
        v = IFCTaintValidator()
        ctx = make_ctx(risk="CRITICAL")
        ctx.state["ifc"] = IFCContext()
        ctx.state["ifc"].tag("user_prompt", TaintLevel.UNTRUSTED)
        ctx.state["ifc"].propagate(["user_prompt"], "system_reboot")  # tainted input flows into sink
        action = type("A", (), {"tool_name": "system_reboot", "arguments": {}})
        with pytest.raises(PolicyViolationError):
            run(v.validate(action, ctx))
