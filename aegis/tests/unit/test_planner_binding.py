"""Unit tests: PlannerNode per-request binding-level least privilege."""
import asyncio

import pytest

from aegis.packages.runtime.nodes.planner import PlannerNode


def make_tool(name, doc="tool"):
    def fn(task: str = "") -> str:
        return "ok"
    fn.__name__ = name
    fn.__doc__ = doc
    return fn


class FakeBoundLLM:
    """Records which tools were bound; returns a canned AIMessage."""

    def __init__(self, label="primary", fail=False):
        self.label = label
        self.fail = fail
        self.bound_tools = None
        self.calls = 0
        from langchain_core.messages import AIMessage

    async def ainvoke(self, messages, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError(f"{self.label} failed")
        from langchain_core.messages import AIMessage
        return AIMessage(content=f"ok-{self.label}")

    def bind_tools(self, tools):
        self.bound_tools = list(tools)
        return self


class _State(dict):
    """Mimics LangGraph State: attribute access + dict.get."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError:
            raise AttributeError(k)


TOOLS = [make_tool("alpha"), make_tool("beta"), make_tool("gamma")]


def _node(**kw):
    primary = FakeBoundLLM("primary")
    node = PlannerNode(primary, all_tools=TOOLS, timeout_seconds=5, **kw)
    return node, primary


def test_no_layer1_context_full_default_binding():
    node, primary = _node()
    state = _State(messages=[])
    prim, _ = node._resolve_models(state)
    assert prim is primary and primary.bound_tools is None


def test_allowlist_binds_exactly_selected():
    node, primary = _node()
    state = _State(messages=[], layer1_context={"allowed_tools": ["beta"]})
    prim, _ = node._resolve_models(state)
    assert [t.__name__ for t in (primary.bound_tools or [])] == ["beta"]
    assert prim is primary


def test_empty_allowlist_binds_none():
    node, primary = _node()
    state = _State(messages=[], layer1_context={"allowed_tools": []})
    prim, _ = node._resolve_models(state)
    # No tools qualified -> bare model, no tool schemas visible to the LLM.
    assert prim is primary and not primary.bound_tools


def test_binding_cached_per_toolset():
    node, primary = _node()
    s1 = _State(messages=[], layer1_context={"allowed_tools": ["alpha"]})
    s2 = _State(messages=[], layer1_context={"allowed_tools": ["alpha"]})
    a1, _ = node._resolve_models(s1)
    a2, _ = node._resolve_models(s2)
    assert a1 is a2
    assert len(node._binding_cache) == 1


def test_fallback_llm_gets_same_selection():
    primary = FakeBoundLLM("primary", fail=True)
    fallback = FakeBoundLLM("fallback")
    node = PlannerNode(primary, fallback_llm=fallback, all_tools=TOOLS, timeout_seconds=5)
    state = _State(messages=[], layer1_context={"allowed_tools": ["gamma"]})

    async def _run():
        return await node(state)

    result = asyncio.run(_run())
    assert [t.__name__ for t in (fallback.bound_tools or [])] == ["gamma"]
    assert "ok-fallback" in str(result["messages"][0].content)
