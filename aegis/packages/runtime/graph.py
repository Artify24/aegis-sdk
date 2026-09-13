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

    # 2. Define and add the Executor (Tool) Node if tools are provided
    if tools:
        executor_node = ExecutorNode(tools, event_bus, hook_manager, timeout_seconds, budget_manager)
        workflow.add_node("executor", executor_node)
        
        # Wire conditional edges from planner to executor/END
        workflow.add_conditional_edges(
            "planner",
            tools_condition,
            {"tools": "executor", "__end__": END}
        )
        # Wire edge from executor back to planner
        workflow.add_edge("executor", "planner")
    else:
        # No tools, just a direct edge from planner to END
        workflow.add_edge("planner", END)

    # 3. Wire dependencies (Set entry point)
    workflow.add_edge(START, "planner")

    # Compile the graph with the checkpointer (memory)
    return workflow.compile(checkpointer=memory)
