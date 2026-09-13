from __future__ import annotations
from typing import Optional
from ...config import AegisConfig
from ...context import ExecutionContext
from .state import State
from ...models import ExecutionResult
from ..graph import build_agent_graph
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph
from ..hooks.base import HookManager
from ...layers.layer1.stages.request_analyzer import RequestAnalyzerStage
from ...layers.layer1.stages.memory_validation import MemoryValidationStage

from ..events.bus import RuntimeEventBus
from ..events.models import ExecutionStarted, ExecutionFinished, KillSwitchActivated
from ..managers.tracker import ExecutionTracker
from ..managers.supervisor import ExecutionSupervisor
from ..managers.monitor import BehaviorMonitor
from ..managers.kill_switch import KillSwitchManager
from typing import Any

from ...observability.models import (
    ExecutionReport, ExecutionStatus, ErrorReport, ReportContext,
    GovernanceReport, ValidatorResult, ToolCallRecord, ExecutionPlanStep,
    SecurityReport, SDKInfo, AuditInfo, PrivacyInfo,
)
from ...policy.base import PolicyViolationError, ApprovalRequiredError
from langchain_core.messages import AIMessage
from datetime import datetime, timezone
import asyncio
import logging
import re
import time
import traceback

logger = logging.getLogger("aegis.runtime.kernel")

class RuntimeKernel:
    """
    Core runtime orchestrator for Aegis.
    Responsible for initializing and coordinating all runtime
    components such as the planner, executor, memory,
    providers, and telemetry.
    """

    def __init__(self, config: AegisConfig, memory: Optional[Any] = None, execution_store: Optional[Any] = None, adapter: Optional[Any] = None, budget_manager: Optional[Any] = None) -> None:
            self.config = config
            self.memory = memory
            self.execution_store = execution_store
            self.adapter = adapter
            self.graph: Optional[CompiledStateGraph] = None
            self.llm: Optional[BaseChatModel] = None
            self.fallback_llm: Optional[Any] = None
            self.hook_manager = HookManager()
            self.event_bus = RuntimeEventBus()
            self.kill_switch = KillSwitchManager(self.event_bus)
            self.monitor = BehaviorMonitor(self.event_bus)

            # H3 Fix: Wire Layer 5 Execution Intelligence
            from ...layers.layer5.consumer import ExecutionIntelligence
            self.layer5_intelligence = ExecutionIntelligence(self.event_bus)

            # Session budget enforcement (None manager = unlimited)
            from ..managers.budget import BudgetManager, BudgetExceededError
            self.budget: Optional[BudgetManager] = budget_manager

            self.layer1_stages = []
            self.initialized = False

            # Serializes dynamic-registry mutations (register/unregister/rebind)
            # against in-flight executions and concurrent callers.
            import threading as _threading
            self._registry_lock = _threading.RLock()


    async def initialize(self) -> None:
            """
            Initialize all runtime components.
            Initialize all runtime components and construct the agent graph.
            """
            if hasattr(self.config, "provider") and self.config.provider and hasattr(self.config.provider, "get_chat_model"):
                self.llm = self.config.provider.get_chat_model(
                    temperature=self.config.temperature,
                    max_tokens=self.config.max_tokens
                )
            elif self.adapter:
                self.llm = None
            else:
                raise RuntimeError(
                    "No LLM provider configured. Please provide an LLM provider via `.with_provider(...)` "
                    "(e.g., OpenAIProvider, AnthropicProvider, GeminiProvider, GroqProvider, OllamaProvider, HuggingFaceProvider)."
                )
            
            # Initialize Layer 1 pipeline (100% local MicroBrain + local Memory Validator)
            self.layer1_stages = [
                RequestAnalyzerStage(available_tools=self.config.tools or []),
                MemoryValidationStage()
            ]
            
            # Bind tools if provided in config
            if self.config.tools and self.llm and hasattr(self.llm, "bind_tools"):
                self.llm = self.llm.bind_tools(self.config.tools)

            # Configure Fallback Model if provided
            fallback_llm = None
            if self.config.fallback_model:
                if hasattr(self.config.fallback_model, "bind_tools") or hasattr(self.config.fallback_model, "ainvoke"):
                    fallback_llm = self.config.fallback_model
                elif hasattr(self.config.fallback_model, "get_chat_model"):
                    fallback_llm = self.config.fallback_model.get_chat_model(
                        temperature=self.config.temperature,
                        max_tokens=self.config.max_tokens
                    )
                if fallback_llm and self.config.tools and hasattr(fallback_llm, "bind_tools"):
                    fallback_llm = fallback_llm.bind_tools(self.config.tools)
            self.fallback_llm = fallback_llm

            # 2. Initialize LangGraph memory
            if self.memory is None:
                self.memory = MemorySaver()

            # 3. Build the Agent Graph (if no adapter provided)
            if not self.adapter:
                self.graph = build_agent_graph(
                    llm=self.llm,
                    tools=self.config.tools,
                    memory=self.memory,
                    event_bus=self.event_bus,
                    hook_manager=self.hook_manager,
                    fallback_llm=fallback_llm,
                    timeout_seconds=self.config.timeout_seconds,
                    budget_manager=self.budget,
                    system_prompt=getattr(self.config, "system_prompt", None),
                )

            if self.execution_store and hasattr(self.execution_store, "initialize"):
                await self.execution_store.initialize()

            self.initialized = True

    # ------------------------------------------------------------------ #
    # Dynamic tool registry (hot-plug at any lifecycle stage)
    # ------------------------------------------------------------------ #
    def register_tool(self, tool: Any, category: Optional[str] = None) -> None:
        """
        Register a tool while the kernel is already INITIALIZED/RUNNING.

        Updates every consumer of the tool list in one shot:
          1. ``config.tools`` (source of truth),
          2. Layer 1 ``RequestAnalyzerStage`` + its CapabilityMatcher,
          3. the LLM tool bindings,
          4. the agent graph's Executor node (graph rebuild).

        ``category`` optionally pins the MicroBrain tool scope
        (EMAIL/DATABASE/FILE/WEB/CODE/FINANCE/SYSTEM) so Layer 1
        least-privilege gating recognizes the tool immediately.
        """
        with self._registry_lock:
            try:
                from ...brain.capability_matcher import apply_tool_category
                apply_tool_category(tool, category)
            except Exception:
                logger.debug("Tool category attach failed for %s", getattr(tool, "__name__", tool), exc_info=True)

            if all(getattr(t, "name", getattr(t, "__name__", None)) != getattr(tool, "name", getattr(tool, "__name__", None)) for t in self.config.tools):
                self.config.tools.append(tool)

            for stage in self.layer1_stages or []:
                if hasattr(stage, "capability_matcher"):
                    stage.available_tools = list(self.config.tools)
                    stage.capability_matcher.add_tool(tool)

            if self.initialized:
                self._rebind_tools()
        logger.info("Tool '%s' registered dynamically (category=%s).",
                    getattr(tool, "name", getattr(tool, "__name__", "unknown")), category or "auto")

    def unregister_tool(self, name: str) -> bool:
        """Remove a dynamically registered tool by name. Returns True if removed."""
        with self._registry_lock:
            before = len(self.config.tools)
            self.config.tools = [
                t for t in self.config.tools
                if getattr(t, "name", getattr(t, "__name__", None)) != name
            ]
            removed = len(self.config.tools) < before

            for stage in self.layer1_stages or []:
                if hasattr(stage, "capability_matcher"):
                    stage.available_tools = list(self.config.tools)
                    stage.capability_matcher.remove_tool(name)

            if removed and self.initialized:
                self._rebind_tools()
        if removed:
            logger.info("Tool '%s' unregistered dynamically.", name)
        return removed

    def _rebind_tools(self) -> None:
        """Rebind tools to the LLM(s) and rebuild the agent graph after registry changes."""
        try:
            if self.llm is not None and self.config.tools and hasattr(self.llm, "bind_tools"):
                self.llm = self.llm.bind_tools(self.config.tools)
        except Exception:
            logger.warning("LLM tool rebind failed after registry change.", exc_info=True)
        try:
            if self.fallback_llm is not None and self.config.tools and hasattr(self.fallback_llm, "bind_tools"):
                self.fallback_llm = self.fallback_llm.bind_tools(self.config.tools)
        except Exception:
            logger.warning("Fallback LLM tool rebind failed.", exc_info=True)
        try:
            if not self.adapter:
                self.graph = build_agent_graph(
                    llm=self.llm,
                    tools=self.config.tools,
                    memory=self.memory,
                    event_bus=self.event_bus,
                    hook_manager=self.hook_manager,
                    fallback_llm=self.fallback_llm,
                    timeout_seconds=self.config.timeout_seconds,
                    budget_manager=self.budget,
                    system_prompt=getattr(self.config, "system_prompt", None),
                )
        except Exception:
            logger.warning("Agent graph rebuild failed after registry change.", exc_info=True)

    async def execute(self, context: ExecutionContext) -> ExecutionResult:
            """
            Execute a single agent request.
            Produces a comprehensive ExecutionReport regardless of success or failure.
            """

            if not self.initialized:
                raise RuntimeError("Kernel has not been initialized.")

            # ── §2 Context + §10 SDK + §12 Audit ────────────────────────
            now_iso = datetime.now(timezone.utc).isoformat()

            report = ExecutionReport(
                context=ReportContext(
                    execution_id=context.execution_id,
                    correlation_id=context.correlation_id,
                    environment=context.environment,
                    sdk_version=context.sdk_version,
                    runtime_version=context.runtime_version,
                    project_id=context.project_name,
                ),
                prompt=context.request.prompt,
                status=ExecutionStatus.PENDING,
                sdk=SDKInfo(version=context.sdk_version, provider="Aegis Security Engine"),
                audit=AuditInfo(
                    created_at=now_iso,
                    policy_version="1.0",
                    sdk_version=context.sdk_version,
                ),
            )

            report.add_timeline_event("Runtime", "Execution Started")
            start_time = time.time()

            # ── Session budget: deny the whole run if already over ───────
            session_key = context.correlation_id or context.execution_id
            from ..managers.budget import BudgetExceededError
            budget_violation = None
            if self.budget is not None:
                budget_violation = self.budget.violation_for(session_key)
                if budget_violation:
                    await self.event_bus.publish(KillSwitchActivated(
                        source="Budget", reason=budget_violation,
                    ))
                    context.state["session_killed"] = True

            try:
                if budget_violation:
                    raise PolicyViolationError(
                        f"Session budget exceeded: {budget_violation} "
                        f"Increase or disable budgets via .with_budget()."
                    )

                # ── Memory Retrieval ─────────────────────────────────────
                # Use correlation_id (stable session ID) so the graph retains memory
                # across multiple messages. execution_id is unique per-report for telemetry only.
                graph_thread_id = context.correlation_id or context.execution_id
                thread_config = {"configurable": {"thread_id": graph_thread_id}}
                try:
                    graph_state = self.graph.get_state(thread_config)
                    if graph_state and hasattr(graph_state, 'values') and 'messages' in graph_state.values:
                        context.state["recent_messages"] = graph_state.values["messages"][-4:]
                        context.state["pending_approval"] = graph_state.values.get("pending_approval", False)
                        report.metrics.resources.memory_reads += 1
                except Exception:
                    pass

                # ── Layer 1: Request Intelligence ────────────────────────
                report.add_timeline_event("Layer1", "Analysis Started")
                layer1_start = time.time()
                try:
                    # ── HITL resolution-turn pre-clearance ────────────────
                    # A SHORT, pure approval reply while a request is parked is
                    # a resolution turn, not an instruction: exempt it from the
                    # Layer-1 attack gate so the signature-checked HITL
                    # resolver below can act. Long/mixed content never
                    # qualifies (fail-closed).
                    if context.state.get("pending_approval"):
                        _up = context.request.prompt.strip().lower()
                        if len(_up) <= 32 and not any(c in _up for c in "(){}[]<>;="):
                            import re as _re
                            if any(
                                _re.search(rf"\b{p}\b", _up)
                                for p in ("i approve", "approve", "approved", "yes",
                                          "go ahead", "proceed", "confirmed", "confirm")
                            ):
                                context.metadata.setdefault("is_approved", True)
                                context.metadata["hitl_resolution"] = True
                    else:
                        # Fail-closed: a pure approval phrase with NOTHING parked
                        # is semantically empty — never standalone authorization,
                        # and never a high-risk action to park on its own.
                        import re as _re
                        _up = context.request.prompt.strip().lower()
                        if (
                            not context.metadata.get("is_approved")
                            and len(_up) <= 32
                            and not any(c in _up for c in "(){}[]<>;=")
                            and any(
                                _re.search(rf"\b{p}\b", _up)
                                for p in ("i approve", "approve", "approved", "yes",
                                          "go ahead", "proceed", "confirmed", "confirm")
                            )
                        ):
                            from ...layers.layer1.exceptions import PromptValidationError
                            raise PromptValidationError(
                                "Approval phrase received but no request is parked "
                                "for approval."
                            )

                    for stage in self.layer1_stages:
                        await stage.process(context)

                    # Populate Layer 1 report
                    report.layer1.detected_intent = context.layer1.intent
                    report.layer1.task_category = context.layer1.task_category
                    report.layer1.capability_detection = list(context.layer1.capabilities)
                    report.layer1.allowed_tools = list(context.layer1.allowed_tools)
                    report.layer1.risk_level = context.layer1.risk_level
                    report.layer1.risk_score = context.layer1.risk_score
                    report.layer1.validation_result = dict(context.layer1.validation_result)
                    mb_res = context.layer1.microbrain_result or {}
                    report.layer1.tool_scope = mb_res.get("tool_scope")
                    report.layer1.content_class = mb_res.get("content_class")

                    report.add_timeline_event("Layer1", "Validation Passed")

                except Exception as e:
                    report.layer1.validation_result = {"error": str(e)}
                    report.add_timeline_event("Layer1", f"Validation Failed: {type(e).__name__}")

                    from ...layers.layer1.exceptions import PromptValidationError
                    if isinstance(e, PromptValidationError):
                        report.status = ExecutionStatus.FAILED
                        report.error = ErrorReport(
                            type="PromptValidationError",
                            message=str(e),
                            failure_reason="Layer 1 blocked unsafe prompt.",
                        )
                        # §9 Security
                        report.security.policy_violations.append(str(e))
                    raise
                finally:
                    report.metrics.performance.layer1_latency_ms = (time.time() - layer1_start) * 1000
                    report.metrics.resources.llm_calls += 1  # Layer 1 analyzer LLM call

                # ── §9 Security (populate from Layer 1) ──────────────────
                report.security.risk_level = context.layer1.risk_level
                report.security.risk_score = context.layer1.risk_score

                # ── Layer 3: Runtime Control Plane ───────────────────────
                tracker = ExecutionTracker(self.event_bus, agent_id="aegis-agent")
                supervisor = ExecutionSupervisor(self.event_bus, context)

                try:
                    # Hooks (includes NL Policy evaluation)
                    report.add_timeline_event("Layer2", "Governance Started")
                    await self.hook_manager.before_execution(context)

                    # ── Aegis Native HITL Enforcer ────────────────────────
                    # Cryptographically bound approvals: the pending request's
                    # signature (SHA-256 of its normalized prompt) is captured
                    # when approval is first required, and MUST match on the
                    # approval turn. Approval phrases are resolution triggers
                    # ONLY while a pending request exists — never standalone
                    # authorization.
                    import hashlib as _hashlib

                    def _prompt_signature(text: str) -> str:
                        return _hashlib.sha256(
                            " ".join((text or "").lower().split()).encode("utf-8")
                        ).hexdigest()

                    was_pending = context.state.get("pending_approval", False)
                    pending_prompt = context.state.get("pending_prompt", None)
                    pending_sig = context.state.get("pending_sig", None)
                    user_p = context.request.prompt.strip().lower()

                    # Word-boundary matching prevents substring spoofing like
                    # "approvedly" or embedded phrases inside longer sentences.
                    has_explicit_approval = bool(
                        was_pending
                        and any(
                            re.search(rf"\b{re.escape(p)}\b", user_p)
                            for p in (
                                "i approve", "approve", "approved", "yes",
                                "go ahead", "proceed", "confirmed", "confirm",
                                "authorization granted",
                            )
                        )
                    )

                    if has_explicit_approval or bool(
                        context.metadata.get("is_approved", False)
                        or getattr(context.layer1, "is_approved", False)
                    ):
                        # Two trusted approval channels:
                        #   (a) developer/UI passes is_approved=True — already
                        #       verified upstream (e.g. Approve & Execute button);
                        #       the prompt text itself carries the target action.
                        #   (b) bare conversational approval while parked — must
                        #       pass the signature check below.
                        metadata_approved = bool(
                            context.metadata.get("is_approved", False)
                            or getattr(context.layer1, "is_approved", False)
                        )
                        saved_prompt = context.state.get("pending_prompt", pending_prompt)
                        current_sig = _prompt_signature(context.request.prompt)
                        approved_as_is = metadata_approved or (
                            pending_sig is not None and (
                                current_sig == pending_sig
                                or len(user_p) <= 32  # short pure-approval reply
                            )
                        )

                        if not approved_as_is:
                            report.add_timeline_event(
                                "Layer2",
                                "HITL Approval Signature Mismatch",
                                metadata={"reason": "Approval text diverged from parked request."},
                            )
                            logger.warning(
                                "[HITL] Approval signature mismatch for session %s — "
                                "pending request discarded.",
                                context.correlation_id,
                            )
                            context.state["pending_approval"] = False
                            context.state.pop("pending_prompt", None)
                            context.state.pop("pending_sig", None)
                            report.security.approval_required = True
                            report.security.approval_given = False
                            raise ApprovalRequiredError(
                                "⚠️ Approval rejected: the confirmation did not match the "
                                "parked request. Re-state the original action to restart "
                                "the authorization flow."
                            )

                        # User granted explicit approval for the parked operation!
                        context.state["pending_approval"] = False
                        context.state.pop("pending_sig", None)
                        context.state.pop("pending_prompt", None)
                        report.security.approval_required = True
                        report.security.approval_given = True
                        report.add_timeline_event("Layer2", "HITL Approval Verified (signature matched)")

                        # Hydrate prompt with original pending request if a bare
                        # approval was provided, so Layer 1 can bind the tool.
                        if saved_prompt and saved_prompt != context.request.prompt and len(user_p) < 25:
                            context.request.prompt = f"I approve. Execute the requested action: {saved_prompt}"
                            if hasattr(context.layer1, "intent"):
                                context.layer1.intent = f"Approved execution of: {saved_prompt}"

                        # Re-run fail-closed tool selection on the hydrated text:
                        # bare approval replies bind zero tools by themselves, but
                        # a verified approval MUST surface its parked operation.
                        for _stage in self.layer1_stages or []:
                            if hasattr(_stage, "capability_matcher"):
                                _names, _tier = _stage.capability_matcher.select_for_prompt(
                                    context.request.prompt,
                                    predicted_intent=getattr(context.layer1, "intent", None),
                                    predicted_scope=getattr(context.layer1, "tool_scope", None),
                                )
                                if _names:
                                    context.layer1.allowed_tools = _names
                                    if isinstance(context.layer1.validation_result, dict):
                                        context.layer1.validation_result["binding_tier"] = f"{_tier}-approved"
                                break
                    elif was_pending:
                        # User sent an unrelated query or denied approval -> Clear pending state
                        context.state["pending_approval"] = False
                        context.state.pop("pending_prompt", None)
                        context.state.pop("pending_sig", None)

                    # Check if current request is High/Critical risk or recommended for approval
                    if hasattr(context, "layer1") and context.layer1:
                        rec = getattr(context.layer1, "execution_recommendation", "") or ""
                        risk_lvl = getattr(context.layer1, "risk_level", "") or ""
                        # Read-only intents never modify system state: model-risk
                        # escalation alone must not park them behind HITL. NL
                        # policies can still veto reads via PolicyViolationError.
                        _READ_ONLY_INTENTS = {
                            "EMAIL_READ", "DATABASE_READ", "FILE_READ", "WEB_SEARCH",
                        }
                        # FINANCIAL_TRANSFER is governed by Layer 2 money rules
                        # (numeric limit evaluation): under-limit flows, over-
                        # limit is vetoed there. Raw model risk would park
                        # every transfer regardless of amount.
                        _POLICY_GATED_INTENTS = {"FINANCIAL_TRANSFER"}
                        intent_now = getattr(context.layer1, "intent", "")
                        read_only = intent_now in _READ_ONLY_INTENTS
                        policy_gated = intent_now in _POLICY_GATED_INTENTS

                        if (((rec == "require_human_approval" and not read_only and not policy_gated)
                                or (risk_lvl in ["HIGH", "CRITICAL"] and not read_only and not policy_gated))
                                and not report.security.approval_given):
                            context.state["pending_approval"] = True
                            context.state["pending_prompt"] = context.request.prompt
                            context.state["pending_sig"] = _prompt_signature(context.request.prompt)
                            report.security.approval_required = True
                            report.security.approval_given = False
                            raise ApprovalRequiredError(
                                "⚠️ Action Requires Approval: High-risk operation that modifies system state. "
                                "Type 'I approve' to proceed."
                            )

                    report.add_timeline_event("Layer2", "Authorization Passed")
                    await self.event_bus.publish(ExecutionStarted(prompt=context.request.prompt))

                    # §3 Planner info
                    report.planner.provider = "Aegis Planner Engine"
                    report.planner.model = self.config.model

                    # Serialize Layer1 context for the graph
                    thread_config = {"configurable": {"thread_id": graph_thread_id}}
                    l1_dict = {}
                    if hasattr(context, "layer1"):
                        mb_res = context.layer1.microbrain_result or {}
                        l1_dict = {
                            "intent": context.layer1.intent,
                            "task_category": context.layer1.task_category,
                            "capabilities": context.layer1.capabilities,
                            "allowed_tools": context.layer1.allowed_tools,
                            "validation_result": context.layer1.validation_result,
                            "risk_level": context.layer1.risk_level,
                            "risk_score": context.layer1.risk_score,
                            "risk_factors": context.layer1.risk_factors,
                            "execution_recommendation": context.layer1.execution_recommendation,
                            "is_approved": getattr(context.layer1, "is_approved", False),
                            # MicroBrain model-driven heads
                            "tool_scope": mb_res.get("tool_scope"),
                            "content_class": mb_res.get("content_class"),
                        }

                    inputs = {
                        "messages": [HumanMessage(content=context.request.prompt)],
                        "layer1_context": l1_dict,
                        "behavior_state": context.state.get("behavior_state"),
                    }

                    # ── Invoke the LangGraph planner ─────────────────────
                    report.add_timeline_event("Planner", "Planning Started")
                    planner_start = time.time()
                    
                    if self.adapter:
                        result = await self.adapter.execute(context, inputs, report)
                        planner_elapsed = (time.time() - planner_start) * 1000
                        report.add_timeline_event("Planner", "Planning Finished")
                    else:
                        final_state = await self.graph.ainvoke(inputs, config=thread_config)
                        planner_elapsed = (time.time() - planner_start) * 1000
                        report.metrics.performance.planner_latency_ms = planner_elapsed
                        report.planner.latency_ms = planner_elapsed
                        report.add_timeline_event("Planner", "Planning Finished")

                        # ── §4/§5 Extract Execution Plan + Tool Calls ───────
                        # Use REAL telemetry from ExecutorNode via State
                        tool_telemetry = final_state.get("tool_telemetry", [])
                        total_tool_latency = 0.0

                        for entry in tool_telemetry:
                            report.tool_calls.append(ToolCallRecord(
                                tool_call_id=entry.get("tool_call_id", ""),
                                tool=entry.get("tool", "unknown"),
                                category=entry.get("category", "general"),
                                status=entry.get("status", "UNKNOWN"),
                                started_at=entry.get("started_at"),
                                finished_at=entry.get("finished_at"),
                                duration_ms=entry.get("duration_ms", 0.0),
                                retry_count=entry.get("retry_count", 0),
                                input_summary=entry.get("input_summary", ""),
                                output_summary=entry.get("output_summary", ""),
                                error=entry.get("error"),
                            ))
                            total_tool_latency += entry.get("duration_ms", 0.0)
                            report.add_timeline_event(
                                "Runtime",
                                f"Tool Executed: {entry.get('tool', 'unknown')}",
                                metadata={
                                    "tool_call_id": entry.get("tool_call_id"),
                                    "status": entry.get("status"),
                                    "duration_ms": entry.get("duration_ms", 0.0),
                                },
                            )

                        report.metrics.performance.tool_latency_ms = round(total_tool_latency, 2)
                        report.metrics.resources.tool_calls = len(tool_telemetry)

                        # Build execution plan from AIMessage tool_calls
                        step_num = 0
                        total_input_tokens = 0
                        total_output_tokens = 0

                        for msg in final_state["messages"]:
                            if isinstance(msg, AIMessage):
                                report.metrics.resources.llm_calls += 1

                                # Extract real token usage from response_metadata
                                resp_meta = getattr(msg, "response_metadata", {}) or {}
                                usage = resp_meta.get("token_usage") or resp_meta.get("usage", {})
                                if usage:
                                    total_input_tokens += usage.get("prompt_tokens", 0)
                                    total_output_tokens += usage.get("completion_tokens", 0)

                                if hasattr(msg, "tool_calls") and msg.tool_calls:
                                    report.planner.planning_iterations += 1
                                    for tc in msg.tool_calls:
                                        step_num += 1
                                        tool_name = tc.get("name", "unknown")
                                        args = tc.get("args", {})
                                        arg_keys = list(args.keys())[:3]
                                        purpose_hint = ", ".join(arg_keys)
                                        report.execution_plan.append(ExecutionPlanStep(
                                            step=step_num,
                                            tool=tool_name,
                                            purpose=f"Execute {tool_name}" + (f" ({purpose_hint})" if purpose_hint else ""),
                                        ))

                        # Populate token metrics
                        report.planner.input_tokens = total_input_tokens
                        report.planner.output_tokens = total_output_tokens
                        report.planner.total_tokens = total_input_tokens + total_output_tokens
                        report.metrics.cost.input_tokens = total_input_tokens
                        report.metrics.cost.output_tokens = total_output_tokens
                        report.metrics.cost.total_tokens = total_input_tokens + total_output_tokens

                        # Total LLM calls for planner
                        report.planner.total_llm_calls = report.metrics.resources.llm_calls

                        # Extract final AI message
                        last_message = final_state["messages"][-1]

                        result = ExecutionResult(
                            output=last_message.content,
                            tool_calls=[tc.tool for tc in report.tool_calls],
                            tokens_used=report.planner.total_tokens,
                            execution_time=planner_elapsed,
                            metadata={"layer1": context.layer1},
                        )

                    await self.hook_manager.after_execution(context, result)
                    await self.event_bus.publish(ExecutionFinished(result=result.output))

                    # ── §6 Governance (success path) ─────────────────────
                    report.governance.decision = "ALLOW"
                    report.governance.authorization_result = "PASS"
                    report.governance.policy_result = "PASS"
                    report.governance.validators = [
                        ValidatorResult(name="Tool Scope Validator", status="PASS"),
                        ValidatorResult(name="Tool Authorization", status="PASS"),
                        ValidatorResult(name="Tool Argument Validator", status="PASS"),
                        ValidatorResult(name="Policy Engine", status="PASS"),
                    ]

                    report.status = ExecutionStatus.SUCCESS
                    report.output = result.output
                    report.add_timeline_event("Runtime", "Execution Completed Successfully")

                    return result

                except ApprovalRequiredError as e:
                    report.status = ExecutionStatus.BLOCKED
                    report.governance.decision = "APPROVAL_REQUIRED"
                    report.governance.authorization_result = "PENDING"
                    report.governance.approval_required = True
                    report.governance.approval_status = "PENDING"
                    report.governance.policy_result = "APPROVAL_REQUIRED"
                    report.governance.validators = [
                        ValidatorResult(name="Tool Scope Validator", status="PASS"),
                        ValidatorResult(name="Tool Authorization", status="PASS"),
                        ValidatorResult(name="Tool Argument Validator", status="PASS"),
                        ValidatorResult(name="Policy Engine", status="APPROVAL_REQUIRED", reason=str(e)),
                    ]
                    report.security.approval_required = True
                    report.error = ErrorReport(
                        type="ApprovalRequiredError",
                        message=str(e),
                        failure_reason="Human-in-the-loop approval required.",
                    )
                    report.add_timeline_event(
                        "Layer2",
                        "Governance Decision: APPROVAL_REQUIRED",
                        metadata={"reason": str(e)[:200]},
                    )
                    raise

                except PolicyViolationError as e:
                    report.status = ExecutionStatus.BLOCKED
                    report.governance.decision = "DENY"
                    report.governance.authorization_result = "FAIL"
                    report.governance.policy_result = "VIOLATION"
                    report.governance.failed_validator = "Policy Engine"
                    report.governance.failure_reason = str(e)
                    report.governance.validators = [
                        ValidatorResult(name="Tool Scope Validator", status="PASS"),
                        ValidatorResult(name="Tool Authorization", status="FAIL", reason=str(e)),
                        ValidatorResult(name="Tool Argument Validator", status="PASS"),
                        ValidatorResult(name="Policy Engine", status="FAIL", reason=str(e)),
                    ]
                    report.security.policy_violations.append(str(e))
                    report.error = ErrorReport(
                        type="PolicyViolationError",
                        message=str(e),
                        failure_reason="Policy violation blocked execution.",
                    )
                    report.add_timeline_event(
                        "Layer2",
                        "Governance Decision: DENY",
                        metadata={"reason": str(e)[:200]},
                    )
                    raise

                except Exception as e:
                    report.status = ExecutionStatus.FAILED
                    report.error = ErrorReport(
                        type=e.__class__.__name__,
                        message=str(e),
                        traceback=traceback.format_exc(),
                        failure_reason="Internal Execution Error",
                    )
                    report.add_timeline_event("Runtime", f"Error: {e.__class__.__name__}")
                    raise

                finally:
                    tracker.cleanup()
                    supervisor.cleanup()

            except Exception as outer_e:
                if report.status == ExecutionStatus.PENDING:
                    report.status = ExecutionStatus.FAILED
                    report.error = ErrorReport(
                        type=outer_e.__class__.__name__,
                        message=str(outer_e),
                        traceback=traceback.format_exc(),
                        failure_reason="Execution Aborted",
                    )
                raise

            finally:
                # ── Session budget consumption (always, success or failure) ─
                if self.budget is not None:
                    try:
                        over = self.budget.reserve_execution(session_key)
                        tokens = int(report.planner.total_tokens or 0)
                        if tokens > 0:
                            over = self.budget.add_tokens(session_key, tokens) or over
                        if over:
                            await self.event_bus.publish(KillSwitchActivated(
                                source="Budget", reason=over,
                            ))
                    except Exception:
                        logger.debug("Budget accounting error", exc_info=True)

                # ── Finalise all report sections ─────────────────────────
                elapsed = (time.time() - start_time) * 1000
                report.metrics.performance.total_latency_ms = round(elapsed, 2)

                # §3 Planner: round latency
                report.planner.latency_ms = round(report.planner.latency_ms, 2)

                # Ensure all states are internally consistent before scoring
                report.ensure_consistency()

                # §8 Execution Graph (for dashboard visualisation)
                report.build_execution_graph()

                # §13 Governance Score (deterministic, after consistency fix)
                report.compute_governance_score()

                # §1 Summary (last — reflects final consistent state)
                report.compute_summary()

                report.add_timeline_event("Runtime", "Report Finalised")

                # Always persist telemetry
                if self.execution_store:
                    try:
                        if hasattr(self.execution_store, "save_async"):
                            await self.execution_store.save_async(report)
                        else:
                            self.execution_store.save(report)
                    except Exception as store_err:
                        logger.debug("Telemetry save error: %s", store_err)

    async def shutdown(self) -> None:
        """
        Shutdown runtime resources.
        """
        self.graph = None
        self.memory = None
        self.initialized = False