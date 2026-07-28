import time
from typing import Any, Dict
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage
from crewai import Crew

from packages.context import ExecutionContext
from packages.observability.models import ExecutionReport, ToolCallRecord, ExecutionPlanStep
from packages.models import ExecutionResult
from packages.adapters.base.adapter import FrameworkAdapter

class CrewAITelemetryHandler(BaseCallbackHandler):
    """
    Captures synchronous and asynchronous callbacks from CrewAI execution.
    CrewAI internally uses LangChain tools and LLMs, so these callbacks will fire.
    """
    def __init__(self, report: ExecutionReport):
        self.report = report
        self.tool_starts: dict[str, dict[str, Any]] = {}
        self.llm_starts: dict[str, float] = {}
        self.step_counter = 0

    def on_llm_start(self, serialized: dict[str, Any], prompts: list[str], **kwargs: Any) -> None:
        run_id = str(kwargs.get("run_id", ""))
        self.llm_starts[run_id] = time.time()
        self.report.metrics.resources.llm_calls += 1

    async def on_llm_start_async(self, serialized: dict[str, Any], prompts: list[str], **kwargs: Any) -> None:
        self.on_llm_start(serialized, prompts, **kwargs)

    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        run_id = str(kwargs.get("run_id", ""))
        start = self.llm_starts.get(run_id, time.time())
        latency = (time.time() - start) * 1000
        self.report.planner.latency_ms += latency
        
        # Check for tool calls to populate execution plan
        if hasattr(response, "generations"):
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

    async def on_llm_end_async(self, response: Any, **kwargs: Any) -> None:
        self.on_llm_end(response, **kwargs)

    def on_tool_start(self, serialized: dict[str, Any], input_str: str, **kwargs: Any) -> None:
        run_id = str(kwargs.get("run_id", ""))
        self.tool_starts[run_id] = {
            "start": time.time(),
            "name": serialized.get("name", "unknown") if serialized else "unknown",
            "input": input_str
        }

    async def on_tool_start_async(self, serialized: dict[str, Any], input_str: str, **kwargs: Any) -> None:
        self.on_tool_start(serialized, input_str, **kwargs)

    def on_tool_end(self, output: str, **kwargs: Any) -> None:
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

    async def on_tool_end_async(self, output: str, **kwargs: Any) -> None:
        self.on_tool_end(output, **kwargs)

    def on_tool_error(self, error: BaseException, **kwargs: Any) -> None:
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

    async def on_tool_error_async(self, error: BaseException, **kwargs: Any) -> None:
        self.on_tool_error(error, **kwargs)


class CrewAIAdapter(FrameworkAdapter):
    """
    Adapter for executing CrewAI crews through Aegis.
    """
    def __init__(self, crew: Crew):
        self.crew = crew

    async def execute(
        self, 
        context: ExecutionContext, 
        inputs: dict[str, Any], 
        report: ExecutionReport
    ) -> ExecutionResult:
        
        # 1. Setup Telemetry Handler
        handler = CrewAITelemetryHandler(report)
        
        # 2. Inject handler into CrewAI agents
        for agent in self.crew.agents:
            if agent.callbacks is None:
                agent.callbacks = []
            agent.callbacks.append(handler)
        
        report.add_timeline_event("Planner", "CrewAI Execution Started")
        start_time = time.time()
        
        # 3. Clean Inputs
        # Extract the user prompt string from inputs
        # CrewAI expects a dictionary of inputs for templating in Task descriptions
        clean_inputs = {}
        if "messages" in inputs and inputs["messages"]:
            # Assuming standard Aegis inputs containing HumanMessage
            prompt = inputs["messages"][-1].content
            clean_inputs["prompt"] = prompt
        else:
            clean_inputs["prompt"] = context.request.prompt
            
        # 4. Invoke Crew
        # CrewAI has kickoff_async
        crew_output = await self.crew.kickoff_async(inputs=clean_inputs)
        
        elapsed = (time.time() - start_time) * 1000
        report.add_timeline_event("Planner", "CrewAI Execution Finished")
        
        output_str = crew_output.raw if hasattr(crew_output, "raw") else str(crew_output)
        
        # 5. Extract token usage if available from CrewOutput
        if hasattr(crew_output, "token_usage") and crew_output.token_usage:
            usage = crew_output.token_usage
            report.planner.input_tokens = getattr(usage, "prompt_tokens", 0)
            report.planner.output_tokens = getattr(usage, "completion_tokens", 0)
            report.planner.total_tokens = getattr(usage, "total_tokens", 0)
            
            report.metrics.cost.input_tokens = report.planner.input_tokens
            report.metrics.cost.output_tokens = report.planner.output_tokens
            report.metrics.cost.total_tokens = report.planner.total_tokens
                
        # 6. Finalize tool metrics
        report.metrics.resources.tool_calls = len(report.tool_calls)
        total_tool_latency = sum(tc.duration_ms for tc in report.tool_calls)
        report.metrics.performance.tool_latency_ms = round(total_tool_latency, 2)
        
        # Update planner calls metrics 
        report.planner.total_llm_calls = report.metrics.resources.llm_calls

        return ExecutionResult(
            output=output_str,
            tool_calls=[tc.tool for tc in report.tool_calls],
            tokens_used=report.planner.total_tokens,
            execution_time=elapsed,
            metadata={"layer1": getattr(context, "layer1", {})}
        )
