from typing import Any
from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import tools_condition
from langgraph.graph.state import CompiledStateGraph
from langgraph.checkpoint.base import BaseCheckpointSaver
from langchain_core.language_models.chat_models import BaseChatModel

from .kernel.state import State
from .nodes.planner import PlannerNode
from .nodes.executor import ExecutorNode

from .events.bus import RuntimeEventBus
from .hooks.base import HookManager


def build_agent_graph(
    llm: BaseChatModel,
    tools: list,
    memory: BaseCheckpointSaver,
    event_bus: RuntimeEventBus = None,
    hook_manager: HookManager = None,
    fallback_llm: BaseChatModel = None,
    timeout_seconds: int = 30,
    budget_manager=None,
    system_prompt: str = None,
    hitl_mode: str = "chat",
    hitl_timeout_seconds: float = 3600.0,
    hitl_poll_interval_seconds: float = 1.0,
    approval_client: Any = None,
    approval_public_keys: dict[str, str] | None = None,
    parking_enabled: bool | None = None,
    security_override_enabled: bool | None = None,
    parked_ledger: Any = None,
    nodes_out: dict[str, Any] | None = None,
    brain: Any = None,
) -> CompiledStateGraph:
    """
    Constructs and returns the compiled LangGraph StateGraph for the agent.
    """
    workflow = StateGraph(State)

    # 1. Define and add the Planner Node (receives the full tool registry so it
    #    can bind only the Layer-1-selected subset per request).
    planner_node = PlannerNode(
        llm, event_bus, hook_manager, fallback_llm, timeout_seconds,
        system_prompt=system_prompt,
        all_tools=tools,
    )
    workflow.add_node("planner", planner_node)
    if nodes_out is not None:
        nodes_out["planner"] = planner_node

    # 2. Define and add the Executor (Tool) Node if tools are provided
    if tools:
        executor_node = ExecutorNode(
            tools,
            event_bus,
            hook_manager,
            timeout_seconds,
            budget_manager,
            hitl_mode=hitl_mode,
            hitl_timeout_seconds=hitl_timeout_seconds,
            hitl_poll_interval_seconds=hitl_poll_interval_seconds,
            approval_client=approval_client,
            approval_public_keys=approval_public_keys,
            parking_enabled=parking_enabled,
            security_override_enabled=security_override_enabled,
            parked_ledger=parked_ledger,
            brain=brain,
        )
        workflow.add_node("executor", executor_node)
        if nodes_out is not None:
            nodes_out["executor"] = executor_node

        workflow.add_conditional_edges(
            "planner",
            tools_condition,
            {"tools": "executor", "__end__": END},
        )
        workflow.add_edge("executor", "planner")
    else:
        workflow.add_edge("planner", END)

    workflow.add_edge(START, "planner")

    return workflow.compile(checkpointer=memory)
