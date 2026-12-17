"""A6 — Framework Adapters for OpenAI, LangChain/LangGraph, OpenAI Agents SDK, and generic runners."""

from __future__ import annotations

from typing import Any, Optional

from .bootstrap import AegisBootstrap
from .llm_wrapper import WrappedLLM
from .tool_wrapper import WrappedToolRunner


def wrap_openai_client(
    client: Any,
    aegis: AegisBootstrap,
    *,
    agent: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    tools: Optional[list[Any]] = None,
) -> WrappedLLM:
    """Wrap an OpenAI-compatible client (OpenAI, Groq, etc.) preserving `.chat.completions.create()`."""
    return aegis.wrap_llm(client, agent=agent, metadata=metadata, tools=tools)


def wrap_langchain_model(
    model: Any,
    aegis: AegisBootstrap,
    *,
    agent: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    tools: Optional[list[Any]] = None,
) -> WrappedLLM:
    """Wrap a LangChain/LangGraph chat model preserving `.bind_tools()`, `.invoke()`, and `.ainvoke()`."""
    return aegis.wrap_llm(model, agent=agent, metadata=metadata, tools=tools)


def wrap_openai_agents_sdk(
    agent_obj: Any,
    aegis: AegisBootstrap,
    *,
    agent: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> Any:
    """Wrap an OpenAI Agents SDK Agent object in-place (wrapping `.model` and `.tool_runner` if present)."""
    resolved_agent = agent or getattr(agent_obj, "name", None) or "default"
    tools = getattr(agent_obj, "tools", None)
    if hasattr(agent_obj, "model") and getattr(agent_obj, "model") is not None:
        agent_obj.model = aegis.wrap_model(
            getattr(agent_obj, "model"),
            agent=resolved_agent,
            metadata=metadata,
            tools=list(tools) if isinstance(tools, list) else None,
        )
    if hasattr(agent_obj, "tool_runner") and getattr(agent_obj, "tool_runner") is not None:
        agent_obj.tool_runner = aegis.wrap_tool_runner(
            getattr(agent_obj, "tool_runner"),
            agent=resolved_agent,
            metadata=metadata,
        )
    return agent_obj


def wrap_tool_runner(
    runner: Any,
    aegis: AegisBootstrap,
    *,
    agent: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    trusted_tools: Optional[set[str]] = None,
) -> WrappedToolRunner:
    """Generic fallback adapter for wrapping any callable or `.run()`/`.arun()` tool runner."""
    return aegis.wrap_tool_runner(runner, agent=agent, metadata=metadata, trusted_tools=trusted_tools)
