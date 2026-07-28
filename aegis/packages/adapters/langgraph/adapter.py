import time
from typing import Any, Dict
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph.state import CompiledStateGraph

from packages.context import ExecutionContext
from packages.observability.models import ExecutionReport, ToolCallRecord, ExecutionPlanStep
from packages.models import ExecutionResult
from packages.adapters.base.adapter import FrameworkAdapter

class AegisTelemetryHandler(AsyncCallbackHandler):
    def __init__(self, report: ExecutionReport):
        self.report = report
        self.tool_starts: dict[str, dict[str, Any]] = {}
        self.llm_starts: dict[str, float] = {}
        self.step_counter = 0

    async def on_llm_start(self, serialized: dict[str, Any], prompts: list[str], **kwargs: Any) -> None:
        run_id = kwargs.get("run_id", "")
        self.llm_starts[str(run_id)] = time.time()
        self.report.metrics.resources.llm_calls += 1

    async def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        run_id = kwargs.get("run_id", "")
        start = self.llm_starts.get(str(run_id), time.time())
        latency = (time.time() - start) * 1000
        self.report.planner.latency_ms += latency
        
        # Extract tokens
        if response.llm_output and "token_usage" in response.llm_output:
            usage = response.llm_output["token_usage"]
            self.report.planner.input_tokens += usage.get("prompt_tokens", 0)
            self.report.planner.output_tokens += usage.get("completion_tokens", 0)
            self.report.planner.total_tokens += usage.get("total_tokens", 0)
            
            self.report.metrics.cost.input_tokens = self.report.planner.input_tokens
            self.report.metrics.cost.output_tokens = self.report.planner.output_tokens
            self.report.metrics.cost.total_tokens = self.report.planner.total_tokens

        # Check for tool calls to populate execution plan
        for gen_list in response.generations:
            for gen in gen_list:
                msg = getattr(gen, "message", None)
                if isinstance(msg, AIMessage) and hasattr(msg, "tool_calls") and msg.tool_calls:
                    self.report.planner.planning_iterations += 1
                    for tc in msg.tool_calls:
                        self.step_counter += 1
                        tool_name = tc.get("name", "unknown")
                        args = tc.get("args", {})
                        arg_keys = list(args.keys())[:3]
                        purpose_hint = ", ".join(arg_keys)
                        self.report.execution_plan.append(ExecutionPlanStep(
                            step=self.step_counter,
                            tool=tool_name,
                            purpose=f"Execute {tool_name}" + (f" ({purpose_hint})" if purpose_hint else ""),
                        ))

    async def on_tool_start(self, serialized: dict[str, Any], input_str: str, **kwargs: Any) -> None:
        run_id = kwargs.get("run_id", "")
        self.tool_starts[str(run_id)] = {
            "start": time.time(),
            "name": serialized.get("name", "unknown") if serialized else "unknown",
            "input": input_str
        }

    async def on_tool_end(self, output: str, **kwargs: Any) -> None:
        run_id = str(kwargs.get("run_id", ""))
        tdata = self.tool_starts.get(run_id)
        if tdata:
            duration = (time.time() - tdata["start"]) * 1000
            tc = ToolCallRecord(
                tool_call_id=run_id,
                tool=tdata["name"],
                status="SUCCESS",
                duration_ms=round(duration, 2),
                input_summary=tdata["input"],
                output_summary=str(output)
            )
            self.report.tool_calls.append(tc)
            self.report.add_timeline_event(
                "Runtime",
                f"Tool Executed: {tdata['name']}",
                metadata={"tool_call_id": run_id, "status": "SUCCESS", "duration_ms": duration}
            )

    async def on_tool_error(self, error: BaseException, **kwargs: Any) -> None:
        run_id = str(kwargs.get("run_id", ""))
        tdata = self.tool_starts.get(run_id)
        if tdata:
            duration = (time.time() - tdata["start"]) * 1000
            tc = ToolCallRecord(
                tool_call_id=run_id,
                tool=tdata["name"],
                status="FAILED",
                duration_ms=round(duration, 2),
                input_summary=tdata["input"],
                error=str(error)
            )
            self.report.tool_calls.append(tc)
            self.report.add_timeline_event(
                "Runtime",
                f"Tool Failed: {tdata['name']}",
                metadata={"tool_call_id": run_id, "status": "FAILED", "duration_ms": duration}
            )

class LangGraphAdapter(FrameworkAdapter):
    """
    Adapter for executing standard LangGraph graphs through Aegis.
    """
    def __init__(self, graph: CompiledStateGraph):
        self.graph = graph

    async def execute(
        self, 
        context: ExecutionContext, 
        inputs: dict[str, Any], 
        report: ExecutionReport
    ) -> ExecutionResult:
        
        # 1. Setup Telemetry Handler
        handler = AegisTelemetryHandler(report)
        
        # 2. Build Config
        graph_thread_id = context.correlation_id or context.execution_id
        config = {
            "configurable": {"thread_id": graph_thread_id},
            "callbacks": [handler]
        }
        
        # 3. Clean Inputs
        # If the user graph doesn't expect layer1_context or behavior_state, 
        # we just pass the messages.
        clean_inputs = {"messages": inputs.get("messages", [HumanMessage(content=context.request.prompt)])}
        
        report.add_timeline_event("Planner", "LangGraph Execution Started")
        start_time = time.time()
        
        # 4. Invoke User Graph
        final_state = await self.graph.ainvoke(clean_inputs, config=config)
        
        elapsed = (time.time() - start_time) * 1000
        report.add_timeline_event("Planner", "LangGraph Execution Finished")
        
        # 5. Extract Final Message
        messages = final_state.get("messages", [])
        output = ""
        if messages:
            last_message = messages[-1]
            if isinstance(last_message, AIMessage):
                output = last_message.content
            else:
                output = str(last_message.content)
                
        # 6. Finalize tool metrics
        report.metrics.resources.tool_calls = len(report.tool_calls)
        total_tool_latency = sum(tc.duration_ms for tc in report.tool_calls)
        report.metrics.performance.tool_latency_ms = round(total_tool_latency, 2)
        
        # Update planner calls metrics 
        report.planner.total_llm_calls = report.metrics.resources.llm_calls

        return ExecutionResult(
            output=output,
            tool_calls=[tc.tool for tc in report.tool_calls],
            tokens_used=report.planner.total_tokens,
            execution_time=elapsed,
            metadata={"layer1": getattr(context, "layer1", {})}
        )
