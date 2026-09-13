"""Unit tests: Dynamic tool registry lifecycle states on the Aegis facade."""
import pytest

from aegis import Aegis
from aegis.packages.aegis import AegisState, AegisStateError


def make_tool(name):
    def fn(task: str = "") -> str:
        return "ok"
    fn.__name__ = name
    fn.__doc__ = f"{name} description."
    return fn


@pytest.fixture()
def agent():
    return Aegis("t", mode="enforce")


class TestLifecycle:
    def test_with_tools_only_in_created(self, agent):
        agent.with_tools([make_tool("a")])
        agent._transition_to(AegisState.INITIALIZED)
        with pytest.raises(AegisStateError):
            agent.with_tools([make_tool("b")])

    def test_register_in_created(self, agent):
        agent.register_tool(make_tool("x"))
        assert "x" in agent.get_registered_tools()

    def test_register_dedupe_by_name(self, agent):
        agent.register_tool(make_tool("dup"))
        agent.register_tool(make_tool("dup"))
        assert agent.get_registered_tools().count("dup") == 1

    def test_unregister_missing_warns_not_raises(self, agent):
        agent.unregister_tool("ghost")  # should not raise

    def test_register_after_errored_raises(self, agent):
        from aegis.packages.aegis import AegisState
        agent._transition_to(AegisState.INITIALIZED)
        agent._transition_to(AegisState.ERRORED)
        with pytest.raises(AegisStateError):
            agent.register_tool(make_tool("y"))


class TestIntrospection:
    def test_plain_function_names(self, agent):
        agent.with_tools([make_tool("plain_fn")])
        assert "plain_fn" in agent.get_registered_tools()

    def test_has_provider_false_initially(self, agent):
        assert agent.has_provider() is False
        assert agent.has_memory() is False
