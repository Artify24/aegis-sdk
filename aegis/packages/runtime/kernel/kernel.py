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
from ...policy.base import (
    ApprovalDeniedError,
    ApprovalIntegrityError,
    ApprovalRequiredError,
    ApprovalTimeoutError,
    ApprovalUnavailableError,
    PolicyViolationError,
    SessionKilledException,
)
from langchain_core.messages import AIMessage
from datetime import datetime, timezone
import asyncio
import hashlib
import hmac
import logging
import os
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

    def __init__(self, config: AegisConfig, memory: Optional[Any] = None, execution_store: Optional[Any] = None, budget_manager: Optional[Any] = None, brain: Optional[Any] = None) -> None:
            self.config = config
            self.memory = memory
            self.execution_store = execution_store
            self._brain = brain
            self._policy_rules: list[str] = []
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

            # Cryptographic secret and per-session store for HITL approvals
            env_secret = os.environ.get("AEGIS_HITL_SECRET", "")
            self._hitl_secret: bytes = env_secret.encode("utf-8") if env_secret else os.urandom(32)
            self._pending_hitl: dict[str, dict[str, Any]] = {}

            # Serializes dynamic-registry mutations (register/unregister/rebind)
            # and HITL store access against concurrent callers.
            import threading as _threading
            self._registry_lock = _threading.RLock()


    async def initialize(self) -> None:
            """
            Initialize all runtime components and construct the agent graph.
            Tools are NOT pre-bound onto self.llm here; PlannerNode binds strictly
            the Layer-1-approved subset per request.
            """
            if hasattr(self.config, "provider") and self.config.provider and hasattr(self.config.provider, "get_chat_model"):
                self.llm = self.config.provider.get_chat_model(
                    temperature=self.config.temperature,
                    max_tokens=self.config.max_tokens
                )
            else:
                raise RuntimeError(
                    "No LLM provider configured. Please provide an LLM provider via `.with_provider(...)` "
                    "(e.g., OpenAIProvider, AnthropicProvider, GeminiProvider, GroqProvider, OllamaProvider, HuggingFaceProvider)."
                )

            # Ensure local Qwen security brain is verified and loaded before graph construction
            if self._brain is None:
                from ...brain.engine import MicroBrainEngine
                self._brain = MicroBrainEngine(defer_load=True)
            if hasattr(self._brain, "ensure_ready"):
                await asyncio.to_thread(self._brain.ensure_ready)

            # Initialize Layer 1 pipeline (100% local Qwen MicroBrain + local Memory Validator)
            self.layer1_stages = [
                RequestAnalyzerStage(available_tools=self.config.tools or [], brain=self._brain),
                MemoryValidationStage()
            ]

            # Configure Fallback Model (kept unbound for per-request least-privilege binding)
            fallback_llm = None
            if self.config.fallback_model:
                if hasattr(self.config.fallback_model, "bind_tools") or hasattr(self.config.fallback_model, "ainvoke"):
                    fallback_llm = self.config.fallback_model
                elif hasattr(self.config.fallback_model, "get_chat_model"):
                    fallback_llm = self.config.fallback_model.get_chat_model(
                        temperature=self.config.temperature,
                        max_tokens=self.config.max_tokens
                    )
            self.fallback_llm = fallback_llm

            # 2. Initialize LangGraph memory
            if self.memory is None:
                self.memory = MemorySaver()

            # 3. Build the Agent Graph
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
                hitl_mode=getattr(self.config, "hitl_mode", "chat"),
                hitl_timeout_seconds=getattr(self.config, "hitl_timeout_seconds", 300.0),
                hitl_poll_interval_seconds=getattr(self.config, "hitl_poll_interval_seconds", 1.0),
                approval_client=getattr(self.config, "approval_client", None),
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
        """Rebuild the agent graph with updated registry tools (LLM stays unbound)."""
        try:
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

            # ── Mode Normalization & Kill Switch Pre-Check ────────────────
            raw_mode = str(
                (context.metadata or {}).get("aegis_mode")
                or getattr(self.config, "mode", "enforce")
                or "enforce"
            ).strip().lower()
            aegis_mode = "monitor" if raw_mode in ("monitor", "monitoring") else "enforce"
            is_monitor = (aegis_mode == "monitor")
            context.metadata["aegis_mode"] = aegis_mode
            hitl_mode = str(
                (context.metadata or {}).get("hitl_mode")
                or getattr(self.config, "hitl_mode", "chat")
                or "chat"
            ).strip().lower()
            report.security.hitl_mode = hitl_mode

            if hitl_mode == "dashboard" and bool(context.metadata.get("is_approved", False)):
                raise ApprovalDeniedError(
                    "hitl_mode='dashboard' rejects inline is_approved=True overrides; "
                    "human approval must come from the control-plane queue."
                )

            session_key = context.correlation_id or context.execution_id

            if self.kill_switch.is_activated(session_key) or context.state.get("session_killed"):
                report.status = ExecutionStatus.KILLED
                report.governance.decision = "DENY"
                report.governance.authorization_result = "FAIL"
                report.governance.failure_reason = "Session terminated by Aegis KillSwitch."
                report.add_timeline_event("Runtime", "Execution Rejected: Session Killed")
                raise SessionKilledException(
                    self.kill_switch.kill_reason(session_key)
                    or "Execution halted: Session was terminated by Aegis KillSwitch."
                )

            # Current task cancellation callback (registered around graph execution
            # so pre-run budget/policy errors surface with their exact exception types)
            current_task = asyncio.current_task()
            def _cancel_current_task() -> None:
                if current_task is not None and not current_task.done():
                    current_task.cancel()

            # ── Session budget: deny the whole run if already over ───────
            from ..managers.budget import BudgetExceededError
            budget_violation = None
            if self.budget is not None:
                budget_violation = self.budget.violation_for(session_key)
                if budget_violation and not is_monitor:
                    context.state["session_killed"] = True
                    self.kill_switch._killed_sessions.add(session_key)
                    self.kill_switch._reasons[session_key] = str(budget_violation)

            try:
                if budget_violation:
                    if is_monitor:
                        context.state.setdefault("monitoring_alerts", []).append({
                            "layer": "budget", "type": "BudgetExceeded", "reason": str(budget_violation)
                        })
                    else:
                        raise PolicyViolationError(
                            f"Session budget exceeded: {budget_violation} "
                            f"Increase or disable budgets via .with_budget()."
                        )

                # ── Memory & HITL Retrieval ──────────────────────────────
                graph_thread_id = context.correlation_id or context.execution_id
                thread_config = {"configurable": {"thread_id": graph_thread_id}}
                try:
                    graph_state = self.graph.get_state(thread_config)
                    if graph_state and hasattr(graph_state, "values"):
                        vals = graph_state.values
                        if vals.get("session_killed"):
                            await self.kill_switch.trigger(
                                source="SessionState", reason="Session was previously killed", session_id=session_key
                            )
                            raise SessionKilledException("Execution halted: Session was previously terminated.")
                        if "messages" in vals:
                            context.state["recent_messages"] = vals["messages"][-4:]
                            report.metrics.resources.memory_reads += 1
                        if vals.get("pending_approval"):
                            context.state["pending_approval"] = True
                            context.state["pending_prompt"] = vals.get("pending_prompt")
                            context.state["pending_sig"] = vals.get("pending_sig")
                        if isinstance(vals.get("ifc_taints"), dict):
                            context.state.setdefault("ifc_taints", {}).update(vals["ifc_taints"])
                except SessionKilledException:
                    raise
                except Exception:
                    pass

                with self._registry_lock:
                    stored_hitl = self._pending_hitl.get(session_key)
                if stored_hitl:
                    context.state["pending_approval"] = True
                    context.state["pending_prompt"] = stored_hitl.get("pending_prompt")
                    context.state["pending_sig"] = stored_hitl.get("pending_sig")

                # ── Layer 1: Request Intelligence ────────────────────────
                report.add_timeline_event("Layer1", "Analysis Started")
                layer1_start = time.time()
                _SHORT_APPROVAL_LEN = 32
                try:
                    _up = context.request.prompt.strip().lower()
                    _is_approval_phrase = (
                        len(_up) <= _SHORT_APPROVAL_LEN
                        and not any(c in _up for c in "(){}[]<>;=")
                        and any(
                            re.search(rf"\b{p}\b", _up)
                            for p in ("i approve", "approve", "approved", "yes",
                                      "go ahead", "proceed", "confirmed", "confirm")
                        )
                    )
                    if hitl_mode == "chat":
                        if context.state.get("pending_approval") and _is_approval_phrase:
                            context.metadata["hitl_resolution"] = True
                        elif (
                            not context.state.get("pending_approval")
                            and not context.metadata.get("is_approved")
                            and _is_approval_phrase
                        ):
                            from ...layers.layer1.exceptions import PromptValidationError
                            msg = "Approval phrase received but no request is parked for approval."
                            if is_monitor:
                                context.state.setdefault("monitoring_alerts", []).append({
                                    "layer": "layer1", "type": "PromptValidationError", "reason": msg
                                })
                            else:
                                raise PromptValidationError(msg)
                    elif _is_approval_phrase:
                        from ...layers.layer1.exceptions import PromptValidationError
                        msg = (
                            f"Chat approval phrases are ignored in hitl_mode={hitl_mode!r}; "
                            "approve via the dashboard queue instead."
                        )
                        if not is_monitor:
                            raise PromptValidationError(msg)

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
                    if is_monitor:
                        logger.warning("Monitor mode (Layer 1): %s", e)
                        context.state.setdefault("monitoring_alerts", []).append({
                            "layer": "layer1", "type": type(e).__name__, "reason": str(e)
                        })
                        report.layer1.validation_result = {"alert": str(e)}
                    else:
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
                            report.security.policy_violations.append(str(e))
                        raise
                finally:
                    report.metrics.performance.layer1_latency_ms = (time.time() - layer1_start) * 1000
                    report.metrics.resources.llm_calls += 1  # Layer 1 analyzer call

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

                    # ── Aegis Native HMAC-Bound HITL Enforcer ──────────────
                    def _prompt_signature(text: str) -> str:
                        payload = f"{session_key}\x00{' '.join((text or '').lower().split())}"
                        return hmac.new(self._hitl_secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()

                    def _park_pending_hitl(prompt_text: str) -> None:
                        sig = _prompt_signature(prompt_text)
                        context.state["pending_approval"] = True
                        context.state["pending_prompt"] = prompt_text
                        context.state["pending_sig"] = sig
                        with self._registry_lock:
                            self._pending_hitl[session_key] = {
                                "pending_approval": True,
                                "pending_prompt": prompt_text,
                                "pending_sig": sig,
                            }
                        try:
                            self.graph.update_state(thread_config, {
                                "pending_approval": True,
                                "pending_prompt": prompt_text,
                                "pending_sig": sig,
                            })
                        except Exception:
                            pass

                    def _clear_pending_hitl() -> None:
                        context.state["pending_approval"] = False
                        context.state.pop("pending_prompt", None)
                        context.state.pop("pending_sig", None)
                        with self._registry_lock:
                            self._pending_hitl.pop(session_key, None)
                        try:
                            self.graph.update_state(thread_config, {
                                "pending_approval": False,
                                "pending_prompt": None,
                                "pending_sig": None,
                            })
                        except Exception:
                            pass

                    if hitl_mode in ("dashboard", "off"):
                        was_pending = False
                        pending_prompt = None
                        pending_sig = None
                        user_p = context.request.prompt.strip().lower()
                        has_explicit_approval = False
                        diverged_approval_attempt = False
                        metadata_approved = False
                    else:
                        was_pending = bool(context.state.get("pending_approval", False))
                        pending_prompt = context.state.get("pending_prompt", None)
                        pending_sig = context.state.get("pending_sig", None)
                        user_p = context.request.prompt.strip().lower()
                        layer1_safe = bool((context.layer1.validation_result or {}).get("is_safe", True))

                        has_approval_wording = any(
                            re.search(rf"\b{re.escape(p)}\b", user_p)
                            for p in (
                                "i approve", "approve", "approved", "yes",
                                "go ahead", "proceed", "confirmed", "confirm",
                                "authorization granted",
                            )
                        )
                        has_explicit_approval = bool(
                            was_pending
                            and len(user_p) <= _SHORT_APPROVAL_LEN
                            and has_approval_wording
                        )
                        diverged_approval_attempt = bool(
                            was_pending
                            and len(user_p) > _SHORT_APPROVAL_LEN
                            and has_approval_wording
                        )
                        metadata_approved = bool(
                            (context.metadata.get("is_approved", False) or getattr(context.layer1, "is_approved", False))
                            and layer1_safe
                        )

                    if has_explicit_approval or diverged_approval_attempt or metadata_approved:
                        saved_prompt = pending_prompt
                        current_sig = _prompt_signature(context.request.prompt)

                        sig_valid = bool(
                            pending_sig
                            and saved_prompt is not None
                            and hmac.compare_digest(_prompt_signature(saved_prompt), pending_sig)
                        )
                        approved_as_is = False
                        if metadata_approved:
                            if was_pending and saved_prompt and len(user_p) > _SHORT_APPROVAL_LEN:
                                approved_as_is = hmac.compare_digest(current_sig, pending_sig) if pending_sig else False
                            else:
                                approved_as_is = True
                        elif was_pending and sig_valid and not diverged_approval_attempt:
                            approved_as_is = (
                                hmac.compare_digest(current_sig, pending_sig)
                                or (has_explicit_approval and len(user_p) <= _SHORT_APPROVAL_LEN)
                            )

                        if not approved_as_is:
                            report.add_timeline_event(
                                "Layer2",
                                "HITL Approval Signature Mismatch",
                                metadata={"reason": "Approval text diverged from parked request."},
                            )
                            logger.warning(
                                "[HITL] Approval signature mismatch for session %s — pending request discarded.",
                                context.correlation_id,
                            )
                            _clear_pending_hitl()
                            report.security.approval_required = True
                            report.security.approval_given = False
                            if is_monitor:
                                context.state.setdefault("monitoring_alerts", []).append({
                                    "layer": "layer2_hitl",
                                    "type": "ApprovalSignatureMismatch",
                                    "reason": "Confirmation diverged from parked request.",
                                })
                            else:
                                raise ApprovalRequiredError(
                                    "⚠️ Approval rejected: the confirmation did not match the "
                                    "parked request. Re-state the original action to restart "
                                    "the authorization flow."
                                )
                        else:
                            _clear_pending_hitl()
                            context.layer1.is_approved = True
                            context.metadata["is_approved"] = True
                            report.security.approval_required = True
                            report.security.approval_given = True
                            report.add_timeline_event("Layer2", "HITL Approval Verified (HMAC matched)")

                            if saved_prompt and saved_prompt != context.request.prompt and len(user_p) <= _SHORT_APPROVAL_LEN:
                                context.request.prompt = f"I approve. Execute the requested action: {saved_prompt}"
                                if hasattr(context.layer1, "intent"):
                                    context.layer1.intent = f"Approved execution of: {saved_prompt}"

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
                        _clear_pending_hitl()

                    # Check if current request is High/Critical risk requiring Layer-2 HITL
                    if hasattr(context, "layer1") and context.layer1:
                        rec = getattr(context.layer1, "execution_recommendation", "") or ""
                        risk_lvl = getattr(context.layer1, "risk_level", "") or ""
                        _READ_ONLY_INTENTS = {
                            "EMAIL_READ", "DATABASE_READ", "FILE_READ", "WEB_SEARCH",
                        }
                        _POLICY_GATED_INTENTS = {"FINANCIAL_TRANSFER"}
                        intent_now = getattr(context.layer1, "intent", "")
                        read_only = intent_now in _READ_ONLY_INTENTS
                        policy_gated = intent_now in _POLICY_GATED_INTENTS

                        if (((rec == "require_human_approval" and not read_only and not policy_gated)
                                or (risk_lvl in ["HIGH", "CRITICAL"] and not read_only and not policy_gated))
                                and not report.security.approval_given):
                            if is_monitor:
                                context.state.setdefault("monitoring_alerts", []).append({
                                    "layer": "layer2_hitl",
                                    "type": "ApprovalRequiredError",
                                    "reason": f"High-risk operation ({intent_now or risk_lvl}) would require HITL approval.",
                                })
                            elif hitl_mode == "off":
                                raise ApprovalDeniedError(
                                    f"High-risk operation ({intent_now or risk_lvl}) denied: hitl_mode='off'."
                                )
                            elif hitl_mode == "dashboard":
                                if not getattr(context.layer1, "allowed_tools", None):
                                    raise ApprovalDeniedError(
                                        f"High-risk operation ({intent_now or risk_lvl}) requires dashboard approval, "
                                        "but no executable tools were bound for action binding."
                                    )
                                context.state["requires_dashboard_approval"] = True
                            else:
                                _park_pending_hitl(context.request.prompt)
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

                    # Serialize Layer1 context + governance state into LangGraph inputs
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
                            "session_killed": bool(context.state.get("session_killed", False)),
                            "aegis_mode": aegis_mode,
                            "hitl_mode": hitl_mode,
                            "requires_dashboard_approval": bool(context.state.get("requires_dashboard_approval", False)),
                            "tool_scope": mb_res.get("tool_scope"),
                            "content_class": mb_res.get("content_class"),
                        }

                    ifc_obj = context.state.get("ifc")
                    ifc_taints = dict(context.state.get("ifc_taints") or {})
                    if ifc_obj is not None and hasattr(ifc_obj, "_taints"):
                        ifc_taints.update({k: getattr(v, "value", str(v)) for k, v in ifc_obj._taints.items()})

                    inputs = {
                        "messages": [HumanMessage(content=context.request.prompt)],
                        "layer1_context": l1_dict,
                        "behavior_state": context.state.get("behavior_state"),
                        "is_approved": bool(getattr(context.layer1, "is_approved", False)) if hitl_mode == "chat" else False,
                        "session_killed": bool(context.state.get("session_killed", False)),
                        "ifc_taints": ifc_taints,
                        "aegis_mode": aegis_mode,
                        "hitl_mode": hitl_mode,
                        "execution_id": context.execution_id,
                        "policy_rules": list(self._policy_rules),
                        "monitoring_alerts": list(context.state.get("monitoring_alerts", [])),
                    }

                    # ── Invoke the LangGraph planner ─────────────────────
                    report.add_timeline_event("Planner", "Planning Started")
                    planner_start = time.time()

                    self.kill_switch.register_cancellable(_cancel_current_task)
                    final_state = await self.graph.ainvoke(inputs, config=thread_config)
                    planner_elapsed = (time.time() - planner_start) * 1000
                    report.metrics.performance.planner_latency_ms = planner_elapsed
                    report.planner.latency_ms = planner_elapsed
                    report.add_timeline_event("Planner", "Planning Finished")

                    # Sync persisted runtime outputs from final_state back to context
                    if isinstance(final_state, dict):
                        if isinstance(final_state.get("ifc_taints"), dict):
                            context.state["ifc_taints"] = dict(final_state["ifc_taints"])
                        merged_alerts = list(context.state.get("monitoring_alerts", []))
                        for al in final_state.get("monitoring_alerts") or []:
                            if al not in merged_alerts:
                                merged_alerts.append(al)
                        if isinstance(l1_dict.get("monitoring_alerts"), list):
                            for al in l1_dict["monitoring_alerts"]:
                                if al not in merged_alerts:
                                    merged_alerts.append(al)
                        context.state["monitoring_alerts"] = merged_alerts

                    # ── §4/§5 Extract Execution Plan + Tool Calls ───────
                    tool_telemetry = final_state.get("tool_telemetry", [])
                    deferred_dash = list((final_state.get("layer1_context") or {}).get("deferred_dashboard_approvals") or [])
                    if (
                        hitl_mode == "dashboard"
                        and not is_monitor
                        and (context.state.get("requires_dashboard_approval") or deferred_dash)
                        and not tool_telemetry
                    ):
                        raise ApprovalDeniedError(
                            deferred_dash[0]
                            if deferred_dash
                            else "Dashboard HITL approval required, but planner produced no approved tool execution."
                        )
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
                            approval_id=entry.get("approval_id"),
                            approval_status=entry.get("approval_status", "NONE"),
                            approved_by=entry.get("approved_by"),
                            approved_at=entry.get("approved_at"),
                            receipt_signature=entry.get("receipt_signature"),
                        ))
                        if entry.get("approval_status") == "APPROVED":
                            report.security.approval_required = True
                            report.security.approval_given = True
                            report.governance.approval_required = True
                            report.governance.approval_status = "APPROVED"
                            report.security.approval_records.append({
                                "approval_id": entry.get("approval_id"),
                                "tool": entry.get("tool"),
                                "tool_call_id": entry.get("tool_call_id"),
                                "approved_by": entry.get("approved_by"),
                                "approved_at": entry.get("approved_at"),
                                "receipt_signature": entry.get("receipt_signature"),
                            })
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
                    all_alerts = list(context.state.get("monitoring_alerts", []))
                    for al in all_alerts:
                        reason = al.get("reason") or str(al)
                        if reason not in report.security.policy_violations:
                            report.security.policy_violations.append(reason)

                    result = ExecutionResult(
                        output=last_message.content,
                        tool_calls=[tc.tool for tc in report.tool_calls],
                        tokens_used=report.planner.total_tokens,
                        execution_time=planner_elapsed,
                        metadata={
                            "layer1": context.layer1,
                            "mode": aegis_mode,
                            "monitoring_alerts": all_alerts,
                        },
                    )

                    await self.hook_manager.after_execution(context, result)
                    await self.event_bus.publish(ExecutionFinished(result=result.output))

                    # ── §6 Governance (reflects real tool/monitor outcome) ──
                    killed_in_run = bool(
                        final_state.get("session_killed")
                        or any(tc.status == "KILLED" for tc in report.tool_calls)
                    )
                    blocked_tools = [tc for tc in report.tool_calls if tc.status == "BLOCKED"]

                    if killed_in_run and not is_monitor:
                        await self.kill_switch.trigger(
                            source="RuntimeKernel",
                            reason="Session terminated by runtime invariant guard.",
                            session_id=session_key,
                        )
                        report.status = ExecutionStatus.KILLED
                        report.governance.decision = "DENY"
                        report.governance.authorization_result = "FAIL"
                        report.governance.policy_result = "VIOLATION"
                        report.governance.failed_validator = "KillSwitch"
                        report.governance.failure_reason = "Session killed during execution."
                        raise SessionKilledException("Execution halted: Session killed during tool execution.")

                    if blocked_tools and not is_monitor:
                        reason = blocked_tools[0].error or "Tool call blocked by Layer 2 Governance."
                        report.governance.decision = "DENY"
                        report.governance.authorization_result = "FAIL"
                        report.governance.policy_result = "VIOLATION"
                        report.governance.failed_validator = "Layer2Governance"
                        report.governance.failure_reason = reason
                        report.governance.validators = [
                            ValidatorResult(name="Tool Scope Validator", status="PASS"),
                            ValidatorResult(name="Tool Authorization", status="FAIL", reason=reason),
                            ValidatorResult(name="Tool Argument Validator", status="FAIL", reason=reason),
                            ValidatorResult(name="Policy Engine", status="FAIL", reason=reason),
                        ]
                        report.status = ExecutionStatus.BLOCKED
                    elif is_monitor and all_alerts:
                        report.governance.decision = "MONITOR_ALERT"
                        report.governance.authorization_result = "PASS"
                        report.governance.policy_result = "MONITORED"
                        report.governance.validators = [
                            ValidatorResult(name="Tool Scope Validator", status="PASS"),
                            ValidatorResult(name="Tool Authorization", status="PASS"),
                            ValidatorResult(name="Tool Argument Validator", status="PASS"),
                            ValidatorResult(name="Policy Engine", status="MONITORED", reason=f"{len(all_alerts)} alert(s) logged"),
                        ]
                        report.status = ExecutionStatus.SUCCESS
                    else:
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
                    report.add_timeline_event("Runtime", "Execution Completed")

                    return result

                except (
                    ApprovalDeniedError,
                    ApprovalTimeoutError,
                    ApprovalUnavailableError,
                    ApprovalIntegrityError,
                ) as e:
                    status_map = {
                        ApprovalDeniedError: "DENIED",
                        ApprovalTimeoutError: "EXPIRED",
                        ApprovalUnavailableError: "UNAVAILABLE",
                        ApprovalIntegrityError: "INTEGRITY_ERROR",
                    }
                    apr_status = status_map.get(type(e), "DENIED")
                    report.status = ExecutionStatus.BLOCKED
                    report.governance.decision = "DENY"
                    report.governance.authorization_result = "FAIL"
                    report.governance.approval_required = True
                    report.governance.approval_status = apr_status
                    report.governance.policy_result = "VIOLATION"
                    report.governance.failure_reason = str(e)
                    report.security.approval_required = True
                    report.security.approval_given = False
                    report.error = ErrorReport(
                        type=type(e).__name__,
                        message=str(e),
                        failure_reason=f"Out-of-band HITL approval failed ({apr_status}).",
                    )
                    report.add_timeline_event(
                        "Layer2",
                        f"Governance Decision: HITL_{apr_status}",
                        metadata={"reason": str(e)[:200]},
                    )
                    raise

                except ApprovalRequiredError as e:
                    if hitl_mode == "chat" and not context.state.get("pending_approval"):
                        _park_pending_hitl(context.request.prompt)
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

                except SessionKilledException as e:
                    report.status = ExecutionStatus.KILLED
                    report.governance.decision = "DENY"
                    report.governance.authorization_result = "FAIL"
                    report.error = ErrorReport(
                        type="SessionKilledException",
                        message=str(e),
                        failure_reason="Session terminated by KillSwitch.",
                    )
                    report.add_timeline_event("Runtime", "Session Killed")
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

                except asyncio.CancelledError:
                    report.status = ExecutionStatus.KILLED
                    report.governance.decision = "DENY"
                    report.error = ErrorReport(
                        type="SessionKilledException",
                        message="Execution cancelled by KillSwitch.",
                        failure_reason="Session terminated by KillSwitch.",
                    )
                    raise SessionKilledException("Execution cancelled by Aegis KillSwitch.")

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
                self.kill_switch.unregister_cancellable(_cancel_current_task)
                # ── Session budget consumption (always, success or failure) ─
                if self.budget is not None:
                    try:
                        over = self.budget.reserve_execution(session_key)
                        tokens = int(report.planner.total_tokens or 0)
                        if tokens > 0:
                            over = self.budget.add_tokens(session_key, tokens) or over
                        if over:
                            await self.event_bus.publish(KillSwitchActivated(
                                source="Budget", reason=over, metadata={"session_id": session_key},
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
                        res = None
                        if hasattr(self.execution_store, "save_async"):
                            res = self.execution_store.save_async(report)
                        elif hasattr(self.execution_store, "save"):
                            res = self.execution_store.save(report)
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception as store_err:
                        logger.warning("Telemetry save error: %s", store_err)

    async def shutdown(self) -> None:
        """
        Shutdown runtime resources.
        """
        self.graph = None
        self.memory = None
        self.initialized = False