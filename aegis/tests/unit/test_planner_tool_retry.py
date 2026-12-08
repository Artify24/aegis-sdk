"""Phase 4 regression tests: PlannerNode one-shot retry on tool-schema failures."""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage
import pytest

from aegis.packages.runtime.nodes.planner import PlannerNode


class BadRequestError(Exception):
    pass


class _State(dict):
    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError as exc:
            raise AttributeError(k) from exc


def get_invoice(invoice_id: str) -> str:
    """Look up an invoice by ID."""
    return invoice_id


class _RetryLLM:
    def __init__(self, failures: list[Exception]):
        self.failures = list(failures)
        self.calls: list[list] = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages, **kwargs):
        self.calls.append(list(messages))
        if len(self.calls) <= len(self.failures):
            raise self.failures[len(self.calls) - 1]
        return AIMessage(
            content="",
            tool_calls=[{"name": "get_invoice", "args": {"invoice_id": "INV-8841"}, "id": "tc_1"}],
        )


def test_planner_retries_once_on_tool_schema_failure():
    llm = _RetryLLM([BadRequestError("tool_use_failed: invalid tool arguments <parameter=invoice_id>")])
    node = PlannerNode(llm, all_tools=[get_invoice], timeout_seconds=5)
    state = _State(messages=[], layer1_context={"allowed_tools": ["get_invoice"]})

    res = asyncio.run(node(state))
    assert len(llm.calls) == 2
    assert res["planner_tool_schema_retries"] == 1
    second_call_text = "\n".join(str(getattr(m, "content", "")) for m in llm.calls[1])
    assert "AEGIS TOOL-CALL REPAIR" in second_call_text
    assert "get_invoice" in second_call_text
    assert res["messages"][0].tool_calls[0]["name"] == "get_invoice"


def test_planner_does_not_retry_context_length_or_auth_or_timeout():
    for exc in (
        BadRequestError("context_length_exceeded: max tokens"),
        BadRequestError("rate_limit reached"),
        BadRequestError("unauthorized: invalid api key"),
        asyncio.TimeoutError("timed out"),
    ):
        llm = _RetryLLM([exc])
        node = PlannerNode(llm, all_tools=[get_invoice], timeout_seconds=5)
        state = _State(messages=[], layer1_context={"allowed_tools": ["get_invoice"]})
        with pytest.raises(RuntimeError):
            asyncio.run(node(state))
        assert len(llm.calls) == 1


def test_planner_second_schema_failure_raises():
    llm = _RetryLLM([
        BadRequestError("tool_use_failed: first bad"),
        BadRequestError("tool_use_failed: second bad"),
    ])
    node = PlannerNode(llm, all_tools=[get_invoice], timeout_seconds=5)
    state = _State(messages=[], layer1_context={"allowed_tools": ["get_invoice"]})

    with pytest.raises(BadRequestError, match="second bad"):
        asyncio.run(node(state))
    assert len(llm.calls) == 2
