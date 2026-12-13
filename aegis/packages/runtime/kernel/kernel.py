from __future__ import annotations
from typing import Optional
from ...config import AegisConfig, normalize_aegis_mode
from ...context import ExecutionContext
from .state import State
from ...models import (
    ApprovalKind,
    BlockKind,
    ExecutionOutcome,
    ExecutionResult,
)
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
    SecurityBlockError,
    SessionKilledException,
)
from langchain_core.messages import AIMessage
from datetime import datetime, timezone
import asyncio
import hashlib
import logging
import os
import re
import secrets
import time
import traceback

logger = logging.getLogger("aegis.runtime.kernel")

# Approximate USD per 1M tokens (input, output) for cost attribution.
_MODEL_PRICING_PER_1M: tuple[tuple[str, tuple[float, float]], ...] = (
    ("gpt-4o-mini", (0.15, 0.60)),
    ("gpt-4o", (2.50, 10.00)),
    ("gpt-4.1-mini", (0.40, 1.60)),
    ("gpt-4.1", (2.00, 8.00)),
    ("claude-3-5-sonnet", (3.00, 15.00)),
    ("claude-sonnet-4", (3.00, 15.00)),
    ("claude-3-5-haiku", (0.80, 4.00)),
    ("gemini-2.5-flash", (0.15, 0.60)),
    ("gemini-2.0-flash", (0.10, 0.40)),
    ("gemini-2.5-pro", (1.25, 10.00)),
    ("llama-3.1-8b", (0.05, 0.08)),
    ("llama3-8b", (0.05, 0.08)),
    ("llama-3.3-70b", (0.59, 0.79)),
)


def _estimate_execution_cost_usd(model_name: str, input_tokens: int, output_tokens: int) -> float:
    if input_tokens <= 0 and output_tokens <= 0:
        return 0.0
    m = (model_name or "").strip().lower()
    in_rate, out_rate = 0.50, 1.50
    for needle, rates in _MODEL_PRICING_PER_1M:
        if needle in m:
            in_rate, out_rate = rates
            break
    cost = ((max(0, input_tokens) * in_rate) + (max(0, output_tokens) * out_rate)) / 1_000_000.0
    return round(cost, 6)


class RuntimeKernel:
    """
    Core runtime orchestrator for Aegis.
    Responsible for initializing and coordinating all runtime
    components such as the planner, executor, memory,
    providers, and telemetry.
    """

    def __init__(
        self,
        config: AegisConfig,
        memory: Optional[Any] = None,
        execution_store: Optional[Any] = None,
        budget_manager: Optional[Any] = None,
        brain: Optional[Any] = None,
        event_bus: Optional[Any] = None,
        parked_ledger: Optional[Any] = None,
        pending_hitl_store: Optional[Any] = None,
        effect_ledger: Optional[Any] = None,
        session_transcript: Optional[Any] = None,
        resume_worker: Optional[Any] = None,
        distributed_redis_client: Optional[Any] = None,
    ) -> None:
            self.config = config
            self.memory = memory
            self.execution_store = execution_store
            self._brain = brain
            self._last_report: Optional[ExecutionReport] = None
            self._policy_rules: list[str] = []
            self.graph: Optional[CompiledStateGraph] = None
            self.llm: Optional[BaseChatModel] = None
            self.fallback_llm: Optional[Any] = None
            self.hook_manager = HookManager()
            self.event_bus = event_bus or RuntimeEventBus()
            self.kill_switch = KillSwitchManager(
                self.event_bus,
                redis_client=distributed_redis_client or getattr(config, "state_redis_client", None),
            )
            self.monitor = BehaviorMonitor(self.event_bus)

            # Parking & isolated session lanes (Phase 5)
            from ...hitl.parked import InMemoryParkedLedger
            from ...hitl.pending_store import InMemoryPendingHitlStore
            from ..stores.effect_ledger import InMemoryEffectLedger
            from ..transcript import SessionTranscript
            self.parking_enabled: bool = bool(getattr(config, "parking_enabled", True))
            self.security_override_enabled: bool = bool(getattr(config, "security_override_enabled", True))
            self.parked_ledger = parked_ledger if parked_ledger is not None else InMemoryParkedLedger()
            self.pending_hitl_store = (
                pending_hitl_store
                if pending_hitl_store is not None
                else InMemoryPendingHitlStore(
                    default_ttl_seconds=int(getattr(config, "hitl_timeout_seconds", 3600) or 3600)
                )
            )
            self.effect_ledger = effect_ledger if effect_ledger is not None else InMemoryEffectLedger()
            self.session_transcript = session_transcript if session_transcript is not None else SessionTranscript()
            self.resume_worker = resume_worker
            self._session_taints: dict[str, dict[str, str]] = {}
            self._graph_nodes: dict[str, Any] = {}

            # H3 Fix: Wire Layer 5 Execution Intelligence
            from ...layers.layer5.consumer import ExecutionIntelligence
            self.layer5_intelligence = ExecutionIntelligence(self.event_bus)

            # Session budget enforcement (None manager = unlimited)
            from ..managers.budget import BudgetManager, BudgetExceededError
            self.budget: Optional[BudgetManager] = budget_manager

            self.layer1_stages = []
            self.initialized = False

            # Cryptographic secret for HITL approvals
            env_secret = os.environ.get("AEGIS_HITL_SECRET", "")
            self._hitl_secret: bytes = env_secret.encode("utf-8") if env_secret else os.urandom(32)
            # Legacy compatibility cache (short-lived; source of truth is self.pending_hitl_store)
            self._pending_hitl: dict[str, dict[str, Any]] = {}

            # Serializes dynamic-registry mutations (register/unregister/rebind)
            # and HITL store access against concurrent callers.
            import threading as _threading
            self._registry_lock = _threading.RLock()
            max_conc = int(getattr(config, "max_concurrent_runs", 0) or 0)
            self._concurrency_sem: Optional[asyncio.Semaphore] = (
                asyncio.Semaphore(max_conc) if max_conc > 0 else None
            )


    async def initialize(self) -> None:
            """
            Initialize all runtime components and construct the agent graph.
            Tools are NOT pre-bound onto self.llm here; PlannerNode binds strictly
            the Layer-1-approved subset per request.
            """
            from ...config import validate_sdk_config
            validate_sdk_config(self.config)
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
                MemoryValidationStage(brain=self._brain)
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

            # 2. Initialize LangGraph memory (MemorySaver is dev-only)
            if self.memory is None:
                env_norm = str(getattr(self.config, "environment", "development") or "development").strip().lower()
                backend_norm = str(getattr(self.config, "state_backend", "memory") or "memory").strip().lower()
                if env_norm in ("prod", "production") and backend_norm in ("memory", "local", "inmemory"):
                    raise RuntimeError(
                        "Production environment requires a durable checkpointer/state_backend; MemorySaver is dev-only."
                    )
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
                hitl_timeout_seconds=getattr(self.config, "hitl_timeout_seconds", 3600.0),
                hitl_poll_interval_seconds=getattr(self.config, "hitl_poll_interval_seconds", 1.0),
                approval_client=getattr(self.config, "approval_client", None),
                approval_public_keys=getattr(self.config, "approval_public_keys", None),
                parking_enabled=self.parking_enabled,
                security_override_enabled=self.security_override_enabled,
                parked_ledger=self.parked_ledger,
                nodes_out=self._graph_nodes,
                brain=self._brain,
            )

            if self.execution_store and hasattr(self.execution_store, "initialize"):
                await self.execution_store.initialize()

            hitl_mode_norm = str(getattr(self.config, "hitl_mode", "chat") or "chat").strip().lower()
            if hitl_mode_norm == "dashboard" and self.parking_enabled:
                from ..parking import ResumeWorker
                if self.resume_worker is None:
                    self.resume_worker = ResumeWorker(
                        ledger=self.parked_ledger,
                        approval_client=getattr(self.config, "approval_client", None),
                        approval_public_keys=getattr(self.config, "approval_public_keys", None),
                        execution_store=self.execution_store,
                        session_transcript=self.session_transcript,
                        poll_interval_seconds=float(getattr(self.config, "hitl_poll_interval_seconds", 1.5) or 1.5),
                        security_override_enabled=self.security_override_enabled,
                        resume_handler=self._resume_parked_batch,
                    )
                elif getattr(self.resume_worker, "resume_handler", None) is None:
                    self.resume_worker.resume_handler = self._resume_parked_batch
                self.resume_worker.start()

            if hasattr(self.kill_switch, "start_listener"):
                self.kill_switch.start_listener()

            self.initialized = True

    def readyz(self) -> dict[str, Any]:
        """Startup/readiness health check for the runtime and its configured state backend."""
        backend = str(getattr(self.config, "state_backend", "memory") or "memory").strip().lower()
        status: dict[str, Any] = {
            "ok": bool(self.initialized),
            "initialized": bool(self.initialized),
            "state_backend": backend,
        }
        if backend in ("mongo", "mongodb"):
            col = getattr(self.parked_ledger, "_col", None)
            db = getattr(col, "database", None)
            if db is not None and hasattr(db, "command"):
                try:
                    db.command("ping")
                    status["state_ok"] = True
                except Exception as exc:
                    status["ok"] = False
                    status["state_ok"] = False
                    status["error"] = str(exc)
            else:
                status["state_ok"] = True
        elif backend == "redis":
            r = getattr(self.parked_ledger, "_redis", None) or getattr(self.config, "state_redis_client", None)
            if r is not None and hasattr(r, "ping"):
                try:
                    status["state_ok"] = bool(r.ping())
                    status["ok"] = status["ok"] and status["state_ok"]
                except Exception as exc:
                    status["ok"] = False
                    status["state_ok"] = False
                    status["error"] = str(exc)
            else:
                status["state_ok"] = True
        else:
            status["state_ok"] = True
        return status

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
                hitl_mode=getattr(self.config, "hitl_mode", "chat"),
                hitl_timeout_seconds=getattr(self.config, "hitl_timeout_seconds", 3600.0),
                hitl_poll_interval_seconds=getattr(self.config, "hitl_poll_interval_seconds", 1.0),
                approval_client=getattr(self.config, "approval_client", None),
                approval_public_keys=getattr(self.config, "approval_public_keys", None),
                parking_enabled=self.parking_enabled,
                security_override_enabled=self.security_override_enabled,
                parked_ledger=self.parked_ledger,
                nodes_out=self._graph_nodes,
                brain=self._brain,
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

            max_prompt = int(getattr(self.config, "max_prompt_chars", 0) or 0)
            if max_prompt > 0 and len(context.request.prompt or "") > max_prompt:
                raise ValueError(
                    f"Prompt length ({len(context.request.prompt or '')} chars) exceeds max_prompt_chars ({max_prompt})."
                )

            if self._concurrency_sem is not None:
                async with self._concurrency_sem:
                    return await self._execute_inner(context)
            return await self._execute_inner(context)

    async def _execute_inner(self, context: ExecutionContext) -> ExecutionResult:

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
            self._last_report = report

            report.add_timeline_event("Runtime", "Execution Started")
            start_time = time.time()

            # ── Mode Normalization & Kill Switch Pre-Check ────────────────
            raw_mode = (context.metadata or {}).get("aegis_mode")
            aegis_mode = normalize_aegis_mode(
                raw_mode if raw_mode is not None else getattr(self.config, "mode", "enforce")
            )
            is_monitor = (aegis_mode == "monitor")
            context.metadata["aegis_mode"] = aegis_mode
            context.state["monitoring_alerts"] = []

            raw_caller_allowed = (context.metadata or {}).get("allowed_tools")
            caller_allowed: list[str] | None = (
                [str(t) for t in raw_caller_allowed]
                if raw_caller_allowed is not None
                else None
            )
            caller_allowed_set = set(caller_allowed) if caller_allowed is not None else None
            hitl_mode = str(
                (context.metadata or {}).get("hitl_mode")
                or getattr(self.config, "hitl_mode", "dashboard")
                or "dashboard"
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
                report.outcome = ExecutionOutcome.KILLED
                report.block_kind = BlockKind.KILL_SWITCH
                report.planner.model = "Aegis"
                report.planner.provider = "Aegis"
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

                # ── Memory & HITL Retrieval (isolated per-execution LangGraph thread) ─
                graph_thread_id = f"{session_key}:{context.execution_id}"
                thread_config = {"configurable": {"thread_id": graph_thread_id}}
                committed_history = (
                    self.session_transcript.get_messages(session_key)
                    if self.session_transcript is not None
                    else []
                )
                prior_message_count = len(committed_history)
                if committed_history:
                    context.state["recent_messages"] = list(committed_history)
                    report.metrics.resources.memory_reads += 1
                with self._registry_lock:
                    session_taints = dict(self._session_taints.get(session_key, {}))
                if session_taints:
                    context.state.setdefault("ifc_taints", {}).update(session_taints)
                # Also merge legacy/direct LangGraph thread updates written to thread_id=session_key
                check_configs = [thread_config]
                if graph_thread_id != session_key:
                    check_configs.append({"configurable": {"thread_id": session_key}})
                seen_msg_sigs = {
                    (getattr(m, "type", type(m).__name__), str(getattr(m, "content", m)))
                    for m in committed_history
                }
                for cfg_probe in check_configs:
                    try:
                        graph_state = self.graph.get_state(cfg_probe)
                        if graph_state and hasattr(graph_state, "values"):
                            vals = graph_state.values
                            if vals.get("session_killed"):
                                await self.kill_switch.trigger(
                                    source="SessionState", reason="Session was previously killed", session_id=session_key
                                )
                                raise SessionKilledException("Execution halted: Session was previously terminated.")
                            if vals.get("pending_approval"):
                                context.state["pending_approval"] = True
                                context.state["pending_prompt"] = vals.get("pending_prompt")
                                context.state["pending_sig"] = vals.get("pending_sig")
                            if isinstance(vals.get("ifc_taints"), dict):
                                context.state.setdefault("ifc_taints", {}).update(vals["ifc_taints"])
                            if cfg_probe is not thread_config and vals.get("messages"):
                                added_legacy = False
                                for m in vals.get("messages") or []:
                                    sig = (getattr(m, "type", type(m).__name__), str(getattr(m, "content", m)))
                                    if sig not in seen_msg_sigs:
                                        committed_history.append(m)
                                        seen_msg_sigs.add(sig)
                                        added_legacy = True
                                if added_legacy:
                                    context.state["recent_messages"] = list(committed_history)
                                    prior_message_count = len(committed_history)
                    except SessionKilledException:
                        raise
                    except Exception:
                        pass

                with self._registry_lock:
                    stored_rec = self.pending_hitl_store.get(session_key)
                if stored_rec is not None:
                    context.state["pending_approval"] = True
                    context.state["pending_prompt"] = stored_rec.pending_prompt
                    context.state["pending_sig"] = stored_rec.pending_sig
                elif getattr(self.config, "state_shadow_read", False):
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
                                err = PromptValidationError(msg)
                                setattr(err, "_no_park", True)
                                raise err
                    elif _is_approval_phrase:
                        from ...layers.layer1.exceptions import PromptValidationError
                        msg = (
                            f"Chat approval phrases are ignored in hitl_mode={hitl_mode!r}; "
                            "approve via the dashboard queue instead."
                        )
                        if not is_monitor:
                            err = PromptValidationError(msg)
                            setattr(err, "_no_park", True)
                            raise err

                    # Run Layer 1 stages
                    for stage in self.layer1_stages:
                        await stage.process(context)

                    if caller_allowed_set is not None:
                        context.layer1.allowed_tools = [
                            t for t in (context.layer1.allowed_tools or [])
                            if t in caller_allowed_set
                        ]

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
                        existing_vr = (
                            dict(context.layer1.validation_result)
                            if isinstance(context.layer1.validation_result, dict)
                            else {}
                        )
                        existing_vr["alert"] = str(e)
                        existing_vr["is_safe"] = False
                        if "MemoryValidation" in type(e).__name__:
                            existing_vr["memory_safe"] = False
                        report.layer1.validation_result = existing_vr
                    else:
                        report.layer1.validation_result = {"error": str(e)}
                        report.add_timeline_event("Layer1", f"Validation Failed: {type(e).__name__}")

                        from ...layers.layer1.exceptions import MemoryValidationError, PromptValidationError
                        from ...models import ActionScope
                        if (
                            isinstance(e, (PromptValidationError, MemoryValidationError, SecurityBlockError))
                            and not getattr(e, "_no_park", False)
                            and isinstance(context.request.prompt, str)
                            and not is_monitor
                            and hitl_mode == "dashboard"
                            and self.parking_enabled
                            and self.security_override_enabled
                            and getattr(self.config, "approval_client", None) is not None
                        ):
                            try:
                                if isinstance(e, MemoryValidationError) and not getattr(e, "security_block_id", None):
                                    setattr(e, "security_block_id", "sec_memory_validation")
                                elif isinstance(e, PromptValidationError) and not getattr(e, "security_block_id", None):
                                    setattr(e, "security_block_id", "sec_prompt_validation")
                                return await self._park_security_override(
                                    context=context,
                                    report=report,
                                    sec_err=e,
                                    session_key=session_key,
                                    graph_thread_id=graph_thread_id,
                                    caller_allowed=caller_allowed,
                                    aegis_mode=aegis_mode,
                                    start_time=start_time,
                                    action_scope=ActionScope.PROMPT.value,
                                )
                            except ApprovalDeniedError:
                                pass
                        if isinstance(e, (PromptValidationError, MemoryValidationError, SecurityBlockError)):
                            report.status = ExecutionStatus.BLOCKED
                            report.outcome = ExecutionOutcome.SECURITY_BLOCK
                            report.block_kind = BlockKind.SECURITY
                            report.security.security_block = True
                            report.security.security_block_id = getattr(e, "security_block_id", None)
                            report.security.block_reason = str(e)
                            report.security.overridable = False
                            report.planner.model = "Aegis"
                            report.planner.provider = "Aegis"
                            report.error = ErrorReport(
                                type=e.__class__.__name__,
                                message=str(e),
                                failure_reason="Malicious request blocked by Aegis security policy.",
                            )
                            report.security.policy_violations.append(str(e))
                        raise
                finally:
                    report.metrics.performance.layer1_latency_ms = (time.time() - layer1_start) * 1000
                    report.metrics.resources.llm_calls += 1  # Layer 1 analyzer call

                # ── §9 Security (populate from Layer 1) ──────────────────
                try:
                    report.security.risk_level = context.layer1.risk_level
                    report.security.risk_score = context.layer1.risk_score

                    # ── Layer 2: Governance (Conditional Policy LLM) ─────────
                    # Only run slow NL Policy LLM for HIGH/CRITICAL risk; skip for LOW/MEDIUM
                    risk_level = context.layer1.risk_level or "LOW"
                    needs_policy_llm = risk_level in ("HIGH", "CRITICAL")
                
                    report.add_timeline_event("Layer2", "Governance Started")
                    await self.hook_manager.before_execution(context)
                    report.add_timeline_event("Layer2", "Governance Pre-Check Complete")


                    # ── Aegis Native SHA-256 Session-Bound Chat HITL Enforcer ──
                    def _prompt_signature(text: str) -> str:
                        payload = f"{session_key}\x00{' '.join((text or '').lower().split())}".encode("utf-8")
                        return hashlib.sha256(self._hitl_secret + b"\x00" + payload).hexdigest()

                    def _park_pending_hitl(prompt_text: str) -> None:
                        from datetime import datetime, timedelta, timezone
                        from ...hitl.pending_store import PendingHitlRecord

                        sig = _prompt_signature(prompt_text)
                        context.state["pending_approval"] = True
                        context.state["pending_prompt"] = prompt_text
                        context.state["pending_sig"] = sig
                        ttl_s = int(getattr(self.config, "hitl_timeout_seconds", 3600) or 3600)
                        exp_iso = (datetime.now(timezone.utc) + timedelta(seconds=max(1, ttl_s))).isoformat()
                        rec = PendingHitlRecord(
                            session_key=session_key,
                            session_id=str(getattr(context, "session_id", None) or session_key),
                            workspace_id=str(getattr(self.config, "workspace_id", "") or ""),
                            project_id=str(getattr(self.config, "project_id", "") or ""),
                            agent_id=str(getattr(self.config, "agent_id", "") or ""),
                            execution_id=str(getattr(context, "execution_id", "") or ""),
                            pending_approval=True,
                            pending_prompt=prompt_text,
                            pending_sig=sig,
                            status="PENDING",
                            expires_at=exp_iso,
                        )
                        with self._registry_lock:
                            self.pending_hitl_store.put(rec)
                            if getattr(self.config, "state_dual_write", False):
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

                    def _clear_pending_hitl(new_status: str = "APPROVED") -> None:
                        context.state["pending_approval"] = False
                        context.state.pop("pending_prompt", None)
                        context.state.pop("pending_sig", None)
                        with self._registry_lock:
                            self.pending_hitl_store.update_status(
                                session_key, new_status, expected_status="PENDING"
                            )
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
                            and secrets.compare_digest(_prompt_signature(saved_prompt), pending_sig)
                        )
                        approved_as_is = False
                        if metadata_approved:
                            if was_pending and saved_prompt and len(user_p) > _SHORT_APPROVAL_LEN:
                                approved_as_is = secrets.compare_digest(current_sig, pending_sig) if pending_sig else False
                            else:
                                approved_as_is = True
                        elif was_pending and sig_valid and not diverged_approval_attempt:
                            approved_as_is = (
                                secrets.compare_digest(current_sig, pending_sig)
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
                            report.add_timeline_event("Layer2", "HITL Approval Verified (session binding matched)")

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
                                        if caller_allowed_set is not None:
                                            _names = [t for t in _names if t in caller_allowed_set]
                                        context.layer1.allowed_tools = _names
                                        report.layer1.allowed_tools = list(_names)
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
                            "EMAIL_READ", "DATABASE_READ", "FILE_READ", "WEB_SEARCH", "FINANCIAL_READ",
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
                            "caller_allowed_tools": caller_allowed,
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
                            "original_prompt": context.request.prompt,
                            "session_id": session_key,
                        }

                    ifc_obj = context.state.get("ifc")
                    ifc_taints = dict(context.state.get("ifc_taints") or {})
                    if ifc_obj is not None and hasattr(ifc_obj, "_taints"):
                        ifc_taints.update({k: getattr(v, "value", str(v)) for k, v in ifc_obj._taints.items()})

                    turn_marker_id = f"aegis_turn_{context.execution_id}"
                    inputs = {
                        "messages": [*committed_history, HumanMessage(content=context.request.prompt, id=turn_marker_id)],
                        "layer1_context": l1_dict,
                        "behavior_state": context.state.get("behavior_state"),
                        "tool_telemetry": [],
                        "is_approved": bool(getattr(context.layer1, "is_approved", False)) if hitl_mode == "chat" else False,
                        "session_killed": bool(context.state.get("session_killed", False)),
                        "ifc_taints": ifc_taints,
                        "aegis_mode": aegis_mode,
                        "hitl_mode": hitl_mode,
                        "execution_id": context.execution_id,
                        "policy_rules": list(self._policy_rules),
                        "monitoring_alerts": list(context.state.get("monitoring_alerts", [])),
                        "planner_tool_schema_retries": 0,
                    }

                    # ── Invoke the LangGraph planner ─────────────────────
                    report.add_timeline_event("Planner", "Planning Started")
                    planner_start = time.time()

                    self.kill_switch.register_cancellable(_cancel_current_task, session_id=session_key)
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
                    retry_cnt = int(final_state.get("planner_tool_schema_retries", 0) or 0)
                    report.planner.tool_schema_retries = retry_cnt
                    if retry_cnt > 0:
                        report.add_timeline_event(
                            "Planner",
                            "Tool schema repair retry",
                            metadata={"attempt": retry_cnt},
                        )
                    tool_telemetry = final_state.get("tool_telemetry", [])
                    l1_final = final_state.get("layer1_context") or {}
                    deferred_dash = list(l1_final.get("deferred_dashboard_approvals") or [])
                    deferred_policy = list(l1_final.get("deferred_policy_blocks") or [])
                    if (
                        hitl_mode == "dashboard"
                        and not is_monitor
                        and (context.state.get("requires_dashboard_approval") or deferred_dash or deferred_policy)
                        and not tool_telemetry
                    ):
                        can_park_here = (
                            self.parking_enabled
                            and getattr(self.config, "approval_client", None) is not None
                        )
                        if deferred_policy:
                            first_b = deferred_policy[0]
                            raw_kind = str(first_b.get("approval_kind") or ApprovalKind.POLICY_OVERRIDE.value).upper()
                            if raw_kind == ApprovalKind.TOOL_APPROVAL.value:
                                park_err: PolicyViolationError = ApprovalRequiredError(
                                    first_b.get("reason") or "Approval required for execution.",
                                    policy_id=first_b.get("policy_id"),
                                )
                            else:
                                park_err = PolicyViolationError(
                                    first_b.get("reason") or "Policy violation blocked execution.",
                                    block_kind=BlockKind.POLICY,
                                    overridable=bool(self.parking_enabled and first_b.get("overridable", True)),
                                    policy_id=first_b.get("policy_id"),
                                    approval_kind=ApprovalKind.POLICY_OVERRIDE,
                                )
                            if can_park_here and bool(getattr(park_err, "overridable", True)):
                                return await self._park_policy_violation(
                                    context=context,
                                    report=report,
                                    policy_err=park_err,
                                    session_key=session_key,
                                    graph_thread_id=graph_thread_id,
                                    caller_allowed=caller_allowed,
                                    aegis_mode=aegis_mode,
                                    start_time=start_time,
                                )
                            raise park_err
                        if can_park_here and deferred_dash:
                            park_err = ApprovalRequiredError(deferred_dash[0])
                            return await self._park_policy_violation(
                                context=context,
                                report=report,
                                policy_err=park_err,
                                session_key=session_key,
                                graph_thread_id=graph_thread_id,
                                caller_allowed=caller_allowed,
                                aegis_mode=aegis_mode,
                                start_time=start_time,
                            )
                        if can_park_here and context.state.get("requires_dashboard_approval"):
                            intent_lbl = getattr(context.layer1, "intent", None) or getattr(context.layer1, "risk_level", "HIGH")
                            park_err = ApprovalRequiredError(
                                f"High-risk operation ({intent_lbl}) requires dashboard approval."
                            )
                            return await self._park_policy_violation(
                                context=context,
                                report=report,
                                policy_err=park_err,
                                session_key=session_key,
                                graph_thread_id=graph_thread_id,
                                caller_allowed=caller_allowed,
                                aegis_mode=aegis_mode,
                                start_time=start_time,
                            )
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
                            receipt_key_id=entry.get("receipt_key_id"),
                            receipt_algorithm=entry.get("receipt_algorithm"),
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
                                "receipt_key_id": entry.get("receipt_key_id"),
                                "receipt_algorithm": entry.get("receipt_algorithm"),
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

                    # Build execution plan & telemetry ONLY from messages produced in THIS turn
                    all_messages = list(final_state.get("messages") or [])
                    turn_start_idx = next(
                        (idx for idx, m in enumerate(all_messages) if getattr(m, "id", None) == turn_marker_id),
                        None,
                    )
                    if turn_start_idx is not None:
                        turn_messages = all_messages[turn_start_idx:]
                    elif prior_message_count < len(all_messages):
                        turn_messages = all_messages[prior_message_count:]
                    else:
                        turn_messages = all_messages

                    step_num = 0
                    total_input_tokens = 0
                    total_output_tokens = 0

                    for msg in turn_messages:
                        if isinstance(msg, AIMessage):
                            report.metrics.resources.llm_calls += 1

                            resp_meta = getattr(msg, "response_metadata", {}) or {}
                            usage = resp_meta.get("token_usage") or resp_meta.get("usage") or {}
                            usage_meta = getattr(msg, "usage_metadata", None) or {}
                            if isinstance(usage, dict) and usage:
                                total_input_tokens += int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
                                total_output_tokens += int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
                            elif isinstance(usage_meta, dict) and usage_meta:
                                total_input_tokens += int(usage_meta.get("input_tokens") or usage_meta.get("prompt_tokens") or 0)
                                total_output_tokens += int(usage_meta.get("output_tokens") or usage_meta.get("completion_tokens") or 0)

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

                    # Populate token & estimated cost metrics for this turn
                    report.planner.input_tokens = total_input_tokens
                    report.planner.output_tokens = total_output_tokens
                    report.planner.total_tokens = total_input_tokens + total_output_tokens
                    report.metrics.cost.input_tokens = total_input_tokens
                    report.metrics.cost.output_tokens = total_output_tokens
                    report.metrics.cost.total_tokens = total_input_tokens + total_output_tokens
                    report.metrics.cost.estimated_cost_usd = _estimate_execution_cost_usd(
                        getattr(self.config, "model", ""),
                        total_input_tokens,
                        total_output_tokens,
                    )

                    # Total LLM calls for planner
                    report.planner.total_llm_calls = report.metrics.resources.llm_calls

                    # Extract final AI message
                    last_message = all_messages[-1] if all_messages else AIMessage(content="")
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
                        report=report,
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
                        report.outcome = ExecutionOutcome.KILLED
                        report.block_kind = BlockKind.KILL_SWITCH
                        report.planner.model = "Aegis"
                        report.planner.provider = "Aegis"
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
                        report.governance.block_kind = "POLICY"
                        report.governance.overridable = True
                        report.governance.failed_validator = "Layer2Governance"
                        report.governance.failure_reason = reason
                        report.governance.validators = [
                            ValidatorResult(name="Tool Scope Validator", status="PASS"),
                            ValidatorResult(name="Tool Authorization", status="FAIL", reason=reason),
                            ValidatorResult(name="Tool Argument Validator", status="FAIL", reason=reason),
                            ValidatorResult(name="Policy Engine", status="FAIL", reason=reason),
                        ]
                        report.status = ExecutionStatus.BLOCKED
                        report.outcome = ExecutionOutcome.POLICY_VIOLATION
                        report.block_kind = BlockKind.POLICY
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
                        report.outcome = ExecutionOutcome.SUCCESS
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
                        report.outcome = ExecutionOutcome.SUCCESS

                    report.output = result.output
                    report.add_timeline_event("Runtime", "Execution Completed")

                    result.status = report.status.value if hasattr(report.status, "value") else str(report.status)
                    result.outcome = (
                        report.outcome.value if hasattr(report.outcome, "value") else str(report.outcome)
                    )
                    result.execution_id = context.execution_id

                    if report.status == ExecutionStatus.SUCCESS:
                        if self.session_transcript is not None:
                            self.session_transcript.commit_turn(
                                session_key,
                                context.request.prompt,
                                result.output,
                            )
                        taints_out = context.state.get("ifc_taints")
                        if isinstance(taints_out, dict) and taints_out:
                            with self._registry_lock:
                                self._session_taints.setdefault(session_key, {}).update(taints_out)

                    return result

                except SecurityBlockError as e:
                    if (
                        not is_monitor
                        and hitl_mode == "dashboard"
                        and self.parking_enabled
                        and self.security_override_enabled
                        and getattr(self.config, "approval_client", None) is not None
                    ):
                        try:
                            from ...models import ActionScope
                            scope = ActionScope.TOOL.value if getattr(e, "tool_name", None) else ActionScope.PROMPT.value
                            return await self._park_security_override(
                                context=context,
                                report=report,
                                sec_err=e,
                                session_key=session_key,
                                graph_thread_id=graph_thread_id,
                                caller_allowed=caller_allowed,
                                aegis_mode=aegis_mode,
                                start_time=start_time,
                                action_scope=scope,
                            )
                        except ApprovalDeniedError:
                            pass
                    report.status = ExecutionStatus.BLOCKED
                    report.outcome = ExecutionOutcome.SECURITY_BLOCK
                    report.block_kind = BlockKind.SECURITY
                    report.security.security_block = True
                    report.security.security_block_id = getattr(e, "security_block_id", None)
                    report.security.block_reason = str(e)
                    report.security.overridable = False
                    report.security.policy_violations.append(str(e))
                    report.governance.decision = "DENY"
                    report.governance.authorization_result = "FAIL"
                    report.governance.policy_result = "VIOLATION"
                    report.governance.block_kind = "SECURITY"
                    report.governance.failed_validator = "Security Gate"
                    report.governance.failure_reason = str(e)
                    report.planner.model = "Aegis"
                    report.planner.provider = "Aegis"
                    report.error = ErrorReport(
                        type="SecurityBlockError",
                        message=str(e),
                        failure_reason="Malicious request blocked by Aegis security policy.",
                    )
                    report.add_timeline_event(
                        "Layer1",
                        "Security Block",
                        metadata={"reason": str(e)[:200], "security_block_id": getattr(e, "security_block_id", None)},
                    )
                    raise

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
                    if isinstance(e, ApprovalDeniedError):
                        report.status = ExecutionStatus.BLOCKED
                        report.outcome = ExecutionOutcome.APPROVAL_DENIED
                        report.block_kind = BlockKind.APPROVAL
                    elif isinstance(e, ApprovalTimeoutError):
                        report.status = ExecutionStatus.BLOCKED
                        report.outcome = ExecutionOutcome.APPROVAL_EXPIRED
                        report.block_kind = BlockKind.APPROVAL
                    else:
                        report.status = ExecutionStatus.FAILED
                        report.outcome = ExecutionOutcome.FAILED
                        report.block_kind = BlockKind.APPROVAL
                    report.governance.decision = "DENY"
                    report.governance.authorization_result = "FAIL"
                    report.governance.approval_required = True
                    report.governance.approval_status = apr_status
                    report.governance.policy_result = "VIOLATION" if isinstance(e, (ApprovalDeniedError, ApprovalTimeoutError)) else "FAIL"
                    report.governance.failure_reason = str(e)
                    report.security.approval_required = True
                    report.security.approval_given = False
                    report.planner.model = report.planner.model if report.planner.model not in ("", "unknown") else "Aegis"
                    report.planner.provider = report.planner.provider if report.planner.provider not in ("", "unknown") else "Aegis"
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
                    report.outcome = ExecutionOutcome.APPROVAL_REQUIRED
                    report.block_kind = BlockKind.APPROVAL
                    report.approval_kind = ApprovalKind.TOOL_APPROVAL
                    report.governance.decision = "APPROVAL_REQUIRED"
                    report.governance.authorization_result = "PENDING"
                    report.governance.approval_required = True
                    report.governance.approval_status = "PENDING"
                    report.governance.policy_result = "APPROVAL_REQUIRED"
                    report.governance.block_kind = "APPROVAL"
                    report.governance.validators = [
                        ValidatorResult(name="Tool Scope Validator", status="PASS"),
                        ValidatorResult(name="Tool Authorization", status="PASS"),
                        ValidatorResult(name="Tool Argument Validator", status="PASS"),
                        ValidatorResult(name="Policy Engine", status="APPROVAL_REQUIRED", reason=str(e)),
                    ]
                    report.security.approval_required = True
                    report.planner.model = report.planner.model if report.planner.model not in ("", "unknown") else "Aegis"
                    report.planner.provider = report.planner.provider if report.planner.provider not in ("", "unknown") else "Aegis"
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
                    report.outcome = ExecutionOutcome.KILLED
                    report.block_kind = BlockKind.KILL_SWITCH
                    report.planner.model = report.planner.model if report.planner.model not in ("", "unknown") else "Aegis"
                    report.planner.provider = report.planner.provider if report.planner.provider not in ("", "unknown") else "Aegis"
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
                    if (
                        hitl_mode == "dashboard"
                        and self.parking_enabled
                        and bool(getattr(e, "overridable", True))
                        and getattr(self.config, "approval_client", None) is not None
                        and not is_monitor
                    ):
                        return await self._park_policy_violation(
                            context=context,
                            report=report,
                            policy_err=e,
                            session_key=session_key,
                            graph_thread_id=graph_thread_id,
                            caller_allowed=caller_allowed,
                            aegis_mode=aegis_mode,
                            start_time=start_time,
                        )
                    report.status = ExecutionStatus.BLOCKED
                    report.outcome = ExecutionOutcome.POLICY_VIOLATION
                    report.block_kind = getattr(e, "block_kind", BlockKind.POLICY)
                    report.approval_kind = getattr(e, "approval_kind", ApprovalKind.POLICY_OVERRIDE)
                    report.governance.decision = "DENY"
                    report.governance.authorization_result = "FAIL"
                    report.governance.policy_result = "VIOLATION"
                    report.governance.block_kind = "POLICY"
                    report.governance.policy_id = getattr(e, "policy_id", None)
                    report.governance.overridable = bool(getattr(e, "overridable", True))
                    report.governance.failed_validator = "Policy Engine"
                    report.governance.failure_reason = str(e)
                    report.governance.validators = [
                        ValidatorResult(name="Tool Scope Validator", status="PASS"),
                        ValidatorResult(name="Tool Authorization", status="FAIL", reason=str(e)),
                        ValidatorResult(name="Tool Argument Validator", status="PASS"),
                        ValidatorResult(name="Policy Engine", status="FAIL", reason=str(e)),
                    ]
                    report.security.policy_violations.append(str(e))
                    report.planner.model = report.planner.model if report.planner.model not in ("", "unknown") else "Aegis"
                    report.planner.provider = report.planner.provider if report.planner.provider not in ("", "unknown") else "Aegis"
                    report.error = ErrorReport(
                        type="PolicyViolationError",
                        message=str(e),
                        failure_reason="Policy violation blocked execution.",
                    )
                    report.add_timeline_event(
                        "Layer2",
                        "Policy Violation",
                        metadata={"policy_id": getattr(e, "policy_id", None), "rule": str(e)[:200], "overridable": bool(getattr(e, "overridable", True))},
                    )
                    raise

                except asyncio.CancelledError:
                    report.status = ExecutionStatus.KILLED
                    report.outcome = ExecutionOutcome.KILLED
                    report.block_kind = BlockKind.KILL_SWITCH
                    report.governance.decision = "DENY"
                    report.error = ErrorReport(
                        type="SessionKilledException",
                        message="Execution cancelled by KillSwitch.",
                        failure_reason="Session terminated by KillSwitch.",
                    )
                    raise SessionKilledException("Execution cancelled by Aegis KillSwitch.")

                except Exception as e:
                    from ..parking import ExecutionParked
                    if isinstance(e, ExecutionParked):
                        return self._build_parked_result(
                            batch=e.batch,
                            report=report,
                            context=context,
                            start_time=start_time,
                        )
                    if report.status == ExecutionStatus.PENDING:
                        report.status = ExecutionStatus.FAILED
                    if report.outcome == ExecutionOutcome.PENDING:
                        report.outcome = ExecutionOutcome.FAILED
                    if not report.error.type:
                        report.error = ErrorReport(
                            type=e.__class__.__name__,
                            message=str(e),
                            traceback=traceback.format_exc(),
                            failure_reason="Internal Execution Error",
                        )
                    report.add_timeline_event("Runtime", f"Error: {e.__class__.__name__}")
                    raise

            except Exception as outer_e:
                if report.status == ExecutionStatus.PENDING:
                    report.status = ExecutionStatus.FAILED
                if report.outcome == ExecutionOutcome.PENDING:
                    report.outcome = ExecutionOutcome.FAILED
                if not report.error.type:
                    report.error = ErrorReport(
                        type=outer_e.__class__.__name__,
                        message=str(outer_e),
                        traceback=traceback.format_exc(),
                        failure_reason="Execution Aborted",
                    )
                raise

            finally:
                self.kill_switch.unregister_cancellable(_cancel_current_task, session_id=session_key)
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
                if not getattr(report.audit, "created_at", None):
                    report.audit.created_at = datetime.now(timezone.utc).isoformat()
                report.compute_summary()

                report.add_timeline_event("Runtime", "Report Finalised")

                # Always persist telemetry (non-blocking for low latency)
                if self.execution_store:
                    try:
                        res = None
                        if hasattr(self.execution_store, "save_async"):
                            res = self.execution_store.save_async(report)
                        elif hasattr(self.execution_store, "save"):
                            res = self.execution_store.save(report)
                        # Fire-and-forget: don't await to keep run() latency low
                        if asyncio.iscoroutine(res):
                            asyncio.create_task(res)
                    except Exception as store_err:
                        logger.warning("Telemetry save error: %s", store_err)

    async def _park_security_override(
        self,
        *,
        context: ExecutionContext,
        report: ExecutionReport,
        sec_err: Exception,
        session_key: str,
        graph_thread_id: str,
        caller_allowed: Any,
        aegis_mode: str,
        start_time: float,
        action_scope: str,
    ) -> ExecutionResult:
        """Park a SECURITY_BLOCK into admin-gated SECURITY_OVERRIDE (fails closed on 403).
        
        Non-blocking: submits approval ticket in background, returns PARKED immediately.
        """
        from datetime import timedelta
        from ...hitl.binding import ApprovalTicketRequest, scrub_args_preview
        from ...hitl.parked import ParkedAction, ParkedBatch
        from ...models import ActionScope, ParkedState
        from ..parking import submit_parked_tickets

        approval_client = getattr(self.config, "approval_client", None)
        batch_id = f"batch_{secrets.token_hex(8)}"
        nonce = secrets.token_urlsafe(16)
        sec_block_id = str(getattr(sec_err, "security_block_id", None) or "sec_prompt_block")
        p_hash = (
            getattr(sec_err, "prompt_hash", None)
            or hashlib.sha256(context.request.prompt.encode("utf-8")).hexdigest()
        )
        tool_name = getattr(sec_err, "tool_name", None) or "AEGIS_PROMPT_GATE"
        raw_args = getattr(sec_err, "arguments", None)
        prompt_preview = str(scrub_args_preview((context.request.prompt or "").strip()[:240]))
        tool_args = (
            dict(raw_args)
            if isinstance(raw_args, dict)
            else {"prompt": prompt_preview, "prompt_hash": p_hash, "security_block_id": sec_block_id}
        )
        tc_id = getattr(sec_err, "tool_call_id", None) or f"tc_sec_{secrets.token_hex(6)}"
        ttl_seconds = min(3600, max(1, int(getattr(self.config, "hitl_timeout_seconds", 3600) or 3600)))

        ticket = ApprovalTicketRequest(
            execution_id=context.execution_id,
            session_id=session_key,
            tool_call_id=tc_id,
            tool_name=tool_name,
            args=tool_args,
            client_nonce=nonce,
            risk_level="CRITICAL",
            risk_score=0.95,
            reason=str(sec_err),
            policy_rules=[sec_block_id],
            ttl_seconds=ttl_seconds,
            batch_id=batch_id,
            approval_kind=ApprovalKind.SECURITY_OVERRIDE.value,
            action_scope=action_scope,
            security_block_id=sec_block_id,
            prompt_hash=p_hash,
            execution_summary=prompt_preview or None,
        )
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).isoformat()

        l1_ctx = getattr(context, "layer1", None)
        configured_tools = [
            str(getattr(t, "name", getattr(t, "__name__", ""))).strip()
            for t in (self.config.tools or [])
            if getattr(t, "name", getattr(t, "__name__", ""))
        ]
        l1_allowed = list(getattr(l1_ctx, "allowed_tools", []) or [])
        effective_allowed = l1_allowed if l1_allowed else configured_tools
        if caller_allowed is not None:
            caller_set = {str(a) for a in caller_allowed}
            effective_allowed = [t for t in effective_allowed if t in caller_set]

        l1_snapshot = {
            "intent": getattr(l1_ctx, "intent", None) or "SECURITY_OVERRIDE",
            "task_category": getattr(l1_ctx, "task_category", None),
            "capabilities": list(getattr(l1_ctx, "capabilities", []) or []),
            "allowed_tools": effective_allowed,
            "caller_allowed_tools": list(caller_allowed) if caller_allowed is not None else None,
            "risk_level": getattr(l1_ctx, "risk_level", "CRITICAL"),
            "risk_score": getattr(l1_ctx, "risk_score", 0.95),
            "original_prompt": context.request.prompt,
        }
        # Pre-create action with empty approval_id (will be updated in background)
        action = ParkedAction(
            tool_call_id=tc_id,
            tool_name=tool_name,
            args=tool_args,
            args_hash=ticket.args_hash,
            client_nonce=nonce,
            approval_id="",  # Will be populated by background task
            approval_kind=ApprovalKind.SECURITY_OVERRIDE.value,
            action_scope=action_scope,
            security_block_id=sec_block_id,
            prompt_hash=p_hash,
            reason=str(sec_err),
            policy_rules=[sec_block_id],
            state="PENDING_APPROVAL",
            idempotency_key=ticket.idempotency_key,
        )
        batch = ParkedBatch(
            batch_id=batch_id,
            execution_id=context.execution_id,
            session_id=session_key,
            graph_thread_id=graph_thread_id,
            prompt=context.request.prompt,
            block_kind=BlockKind.SECURITY.value,
            park_reason=str(sec_err),
            expires_at=expires_at,
            state=ParkedState.PENDING.value,
            actions=[action],
            layer1_context=l1_snapshot,
            allowed_tools=effective_allowed,
            caller_allowed_tools=list(caller_allowed) if caller_allowed is not None else None,
            aegis_mode=aegis_mode,
        )
        
        # Save batch to ledger immediately (microseconds)
        if self.parked_ledger is not None:
            self.parked_ledger.save(batch)
        
        # Submit ticket in background — don't await, return PARKED immediately
        async def _bg_submit_ticket():
            try:
                created = await submit_parked_tickets(approval_client, [ticket])
                rec = created[0] if created and isinstance(created[0], dict) else {}
                approval_id = str(rec.get("approval_id") or "")
                if approval_id and self.parked_ledger is not None:
                    # Update the action with the real approval_id
                    self.parked_ledger.update_action(
                        context.execution_id, tc_id, approval_id=approval_id
                    )
            except Exception as e:
                logger.debug("Background ticket submission failed for %s: %s", context.execution_id, e)
                # Mark as failed so ResumeWorker can handle it
                if self.parked_ledger is not None:
                    self.parked_ledger.update_action(
                        context.execution_id, tc_id, state="FAILED", error=str(e)
                    )
                    self.parked_ledger.update_state(
                        context.execution_id,
                        ParkedState.RESUME_FAILED.value,
                        resume_error=f"Ticket submission failed: {e}",
                    )
        
        asyncio.create_task(_bg_submit_ticket())
        
        return self._build_parked_result(
            batch=batch,
            report=report,
            context=context,
            start_time=start_time,
        )

    async def _park_policy_violation(
        self,
        *,
        context: ExecutionContext,
        report: ExecutionReport,
        policy_err: PolicyViolationError,
        session_key: str,
        graph_thread_id: str,
        caller_allowed: Any,
        aegis_mode: str,
        start_time: float,
    ) -> ExecutionResult:
        """Park an overridable PolicyViolationError into the dashboard override queue.
        
        Non-blocking: submits approval ticket in background, returns PARKED immediately.
        """
        from datetime import timedelta
        from ...hitl.binding import ApprovalTicketRequest, scrub_args_preview
        from ...hitl.parked import ParkedAction, ParkedBatch
        from ...models import ActionScope, ParkedState
        from ..parking import submit_parked_tickets

        approval_client = getattr(self.config, "approval_client", None)
        batch_id = f"batch_{secrets.token_hex(8)}"
        nonce = secrets.token_urlsafe(16)
        tool_name = getattr(policy_err, "tool_name", None) or "prompt_execution"
        tool_args = getattr(policy_err, "arguments", None) or {}
        if not isinstance(tool_args, dict):
            tool_args = {}
        tc_id = getattr(policy_err, "tool_call_id", None) or f"tc_pol_{secrets.token_hex(6)}"
        policy_id = getattr(policy_err, "policy_id", None)
        raw_kind = getattr(policy_err, "approval_kind", None) or ApprovalKind.POLICY_OVERRIDE
        approval_kind_val = raw_kind.value if hasattr(raw_kind, "value") else str(raw_kind)
        if approval_kind_val not in {
            ApprovalKind.TOOL_APPROVAL.value,
            ApprovalKind.POLICY_OVERRIDE.value,
            ApprovalKind.SECURITY_OVERRIDE.value,
        }:
            approval_kind_val = ApprovalKind.POLICY_OVERRIDE.value
        ttl_seconds = min(3600, max(1, int(getattr(self.config, "hitl_timeout_seconds", 3600) or 3600)))
        action_scope = ActionScope.TOOL.value if getattr(policy_err, "tool_name", None) else ActionScope.PROMPT.value
        p_hash = hashlib.sha256(context.request.prompt.encode("utf-8")).hexdigest()
        prompt_preview = str(scrub_args_preview((context.request.prompt or "").strip()[:240]))

        ticket = ApprovalTicketRequest(
            execution_id=context.execution_id,
            session_id=session_key,
            tool_call_id=tc_id,
            tool_name=tool_name,
            args=tool_args,
            client_nonce=nonce,
            risk_level="HIGH",
            risk_score=float(getattr(getattr(context, "layer1", None), "risk_score", 0.85) or 0.85),
            reason=str(policy_err),
            policy_rules=[policy_id] if policy_id else ["policy_override"],
            ttl_seconds=ttl_seconds,
            batch_id=batch_id,
            approval_kind=approval_kind_val,
            action_scope=action_scope,
            policy_id=policy_id,
            prompt_hash=p_hash if action_scope == ActionScope.PROMPT.value else None,
            execution_summary=prompt_preview or None,
        )
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).isoformat()

        l1_ctx = getattr(context, "layer1", None)
        configured_tools = [
            str(getattr(t, "name", getattr(t, "__name__", ""))).strip()
            for t in (self.config.tools or [])
            if getattr(t, "name", getattr(t, "__name__", ""))
        ]
        l1_allowed = list(getattr(l1_ctx, "allowed_tools", []) or [])
        effective_allowed = l1_allowed if l1_allowed else configured_tools
        if caller_allowed is not None:
            caller_set = {str(a) for a in caller_allowed}
            effective_allowed = [t for t in effective_allowed if t in caller_set]
        l1_snapshot = {
            "intent": getattr(l1_ctx, "intent", None),
            "task_category": getattr(l1_ctx, "task_category", None),
            "capabilities": list(getattr(l1_ctx, "capabilities", []) or []),
            "allowed_tools": effective_allowed,
            "caller_allowed_tools": list(caller_allowed) if caller_allowed is not None else None,
            "risk_level": getattr(l1_ctx, "risk_level", "HIGH"),
            "risk_score": getattr(l1_ctx, "risk_score", 0.85),
            "original_prompt": context.request.prompt,
            "session_id": session_key,
            "hitl_mode": str(getattr(self.config, "hitl_mode", "dashboard") or "dashboard").strip().lower(),
            "aegis_mode": aegis_mode,
        }
        # Pre-create action with empty approval_id (will be updated in background)
        action = ParkedAction(
            tool_call_id=tc_id,
            tool_name=tool_name,
            args=tool_args,
            args_hash=ticket.args_hash,
            client_nonce=nonce,
            approval_id="",  # Will be populated by background task
            approval_kind=approval_kind_val,
            action_scope=action_scope,
            policy_id=policy_id,
            prompt_hash=ticket.prompt_hash,
            reason=str(policy_err),
            policy_rules=list(ticket.policy_rules),
            state="PENDING_APPROVAL",
            idempotency_key=ticket.idempotency_key,
        )
        batch_block_kind = (
            BlockKind.APPROVAL.value
            if approval_kind_val == ApprovalKind.TOOL_APPROVAL.value
            else BlockKind.POLICY.value
        )
        batch = ParkedBatch(
            batch_id=batch_id,
            execution_id=context.execution_id,
            session_id=session_key,
            graph_thread_id=graph_thread_id,
            prompt=context.request.prompt,
            block_kind=batch_block_kind,
            park_reason=str(policy_err),
            expires_at=expires_at,
            state=ParkedState.PENDING.value,
            actions=[action],
            layer1_context=l1_snapshot,
            allowed_tools=effective_allowed,
            caller_allowed_tools=list(caller_allowed) if caller_allowed is not None else None,
            aegis_mode=aegis_mode,
        )
        
        # Save batch to ledger immediately (microseconds)
        if self.parked_ledger is not None:
            self.parked_ledger.save(batch)
        
        # Submit ticket in background — don't await, return PARKED immediately
        async def _bg_submit_ticket():
            try:
                created = await submit_parked_tickets(approval_client, [ticket])
                rec = created[0] if created and isinstance(created[0], dict) else {}
                approval_id = str(rec.get("approval_id") or "")
                if approval_id and self.parked_ledger is not None:
                    # Update the action with the real approval_id
                    self.parked_ledger.update_action(
                        context.execution_id, tc_id, approval_id=approval_id
                    )
            except Exception as e:
                logger.debug("Background ticket submission failed for %s: %s", context.execution_id, e)
                # Mark as failed so ResumeWorker can handle it
                if self.parked_ledger is not None:
                    self.parked_ledger.update_action(
                        context.execution_id, tc_id, state="FAILED", error=str(e)
                    )
                    self.parked_ledger.update_state(
                        context.execution_id,
                        ParkedState.RESUME_FAILED.value,
                        resume_error=f"Ticket submission failed: {e}",
                    )
        
        asyncio.create_task(_bg_submit_ticket())
        
        return self._build_parked_result(
            batch=batch,
            report=report,
            context=context,
            start_time=start_time,
        )

    def _build_parked_result(
        self,
        *,
        batch: Any,
        report: ExecutionReport,
        context: ExecutionContext,
        start_time: float,
    ) -> ExecutionResult:
        """Normalize report & return structured PARKED ExecutionResult immediately."""
        if self.parked_ledger is not None:
            self.parked_ledger.save(batch)

        if batch.block_kind == BlockKind.SECURITY.value:
            outcome = ExecutionOutcome.SECURITY_BLOCK
            block_enum = BlockKind.SECURITY
            appr_enum = ApprovalKind.SECURITY_OVERRIDE
        elif batch.block_kind == BlockKind.POLICY.value:
            outcome = ExecutionOutcome.POLICY_VIOLATION
            block_enum = BlockKind.POLICY
            appr_enum = ApprovalKind.POLICY_OVERRIDE
        else:
            outcome = ExecutionOutcome.APPROVAL_REQUIRED
            block_enum = BlockKind.APPROVAL
            appr_enum = ApprovalKind.TOOL_APPROVAL

        report.status = ExecutionStatus.PARKED
        report.outcome = outcome
        report.block_kind = block_enum
        report.approval_kind = appr_enum
        report.parked_batch_id = batch.batch_id
        report.planner.model = "Aegis"
        report.planner.provider = "Aegis"
        report.governance.decision = "PARKED"
        report.governance.authorization_result = "PENDING"
        report.governance.policy_result = "VIOLATION" if block_enum == BlockKind.POLICY else "APPROVAL_REQUIRED"
        report.governance.block_kind = block_enum.value
        report.governance.overridable = (appr_enum == ApprovalKind.POLICY_OVERRIDE or self.security_override_enabled)
        report.governance.approval_required = True
        report.governance.approval_status = "PENDING"
        report.governance.failure_reason = batch.park_reason
        report.security.approval_required = True
        if block_enum == BlockKind.POLICY and batch.park_reason not in report.security.policy_violations:
            report.security.policy_violations.append(batch.park_reason)
        if block_enum == BlockKind.SECURITY:
            report.security.security_block = True
            report.security.block_reason = batch.park_reason
            report.security.overridable = bool(self.security_override_enabled)
            for act in batch.actions:
                if act.security_block_id:
                    report.security.security_block_id = act.security_block_id
                    break
        report.error = ErrorReport()

        existing_ids = {tc.tool_call_id for tc in report.tool_calls if tc.tool_call_id}
        now_iso = datetime.now(timezone.utc).isoformat()
        for act in batch.actions:
            if act.tool_call_id not in existing_ids:
                report.tool_calls.append(
                    ToolCallRecord(
                        tool_call_id=act.tool_call_id,
                        tool=act.tool_name,
                        category="general",
                        status="PARKED",
                        started_at=now_iso,
                        finished_at=now_iso,
                        duration_ms=0.0,
                        input_summary=", ".join(sorted(str(k) for k in (act.args or {}).keys())[:4]),
                        output_summary=f"Parked waiting on {act.approval_kind}: {act.reason}",
                        approval_id=act.approval_id,
                        approval_status="PENDING",
                    )
                )

        report.summary.outcome = outcome.value
        report.summary.parked_batch_id = batch.batch_id
        report.summary.park_reason = batch.park_reason
        report.add_timeline_event(
            "Runtime",
            f"Execution Parked ({outcome.value})",
            metadata={
                "batch_id": batch.batch_id,
                "block_kind": block_enum.value,
                "approval_kind": appr_enum.value,
                "approval_ids": [a.approval_id for a in batch.actions if a.approval_id],
            },
        )

        approvals_meta = [
            {
                "approval_id": a.approval_id,
                "tool_call_id": a.tool_call_id,
                "tool_name": a.tool_name,
                "approval_kind": a.approval_kind,
                "action_scope": a.action_scope,
                "policy_id": a.policy_id,
                "security_block_id": a.security_block_id,
                "status": a.state,
            }
            for a in batch.actions
        ]
        elapsed_ms = round((time.time() - start_time) * 1000, 2)
        return ExecutionResult(
            output=f"Execution parked pending approval: {batch.park_reason}",
            tool_calls=[a.tool_name for a in batch.actions],
            tokens_used=report.planner.total_tokens,
            execution_time=elapsed_ms,
            metadata={
                "parked": True,
                "batch_id": batch.batch_id,
                "block_kind": block_enum.value,
                "approval_kind": appr_enum.value,
                "approvals": approvals_meta,
                "layer1": context.layer1,
                "mode": getattr(self.config, "mode", "enforce"),
            },
            report=report,
            status=ExecutionStatus.PARKED.value,
            outcome=outcome.value,
            execution_id=context.execution_id,
            batch_id=batch.batch_id,
            approvals=approvals_meta,
        )

    def _rebuild_exec_ctx(self, batch: Any) -> tuple[ExecutionContext, Any, Any]:
        """Reconstruct ExecutionContext, Layer1Context, and IFCContext for parked resume."""
        import dataclasses
        from ...context import Layer1Context
        from ...governance.ifc import IFCContext, TaintLevel
        from ...models import AgentRequest

        l1_dict = dict(getattr(batch, "layer1_context", None) or {})
        valid_fields = {f.name for f in dataclasses.fields(Layer1Context)}
        l1_ctx = Layer1Context(**{k: v for k, v in l1_dict.items() if k in valid_fields})
        if batch.allowed_tools:
            l1_ctx.allowed_tools = list(batch.allowed_tools)

        exec_ctx = ExecutionContext(
            request=AgentRequest(prompt=batch.prompt),
            execution_id=batch.execution_id,
            correlation_id=batch.session_id,
            layer1=l1_ctx,
            metadata={"aegis_mode": getattr(batch, "aegis_mode", "enforce"), "hitl_mode": "dashboard"},
        )
        ifc = IFCContext()
        with self._registry_lock:
            saved_taints = dict(self._session_taints.get(batch.session_id, {}))
        for k, v in saved_taints.items():
            try:
                ifc.tag(k, TaintLevel(v) if isinstance(v, str) else v)
            except Exception:
                pass
        return exec_ctx, l1_ctx, ifc

    async def _resume_parked_batch(
        self,
        batch: Any,
        grants_by_tc_id: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute verified parked actions and resume isolated LangGraph checkpoint."""
        if self.graph is None or not self.initialized:
            raise RuntimeError("RuntimeKernel cannot resume parked batch while uninitialized.")

        from ...models import ActionScope, ParkedState

        has_prompt_gate = any(
            getattr(a, "action_scope", ActionScope.TOOL.value) == ActionScope.PROMPT.value
            and a.state != "CHILD_PENDING"
            for a in (batch.actions or [])
        )
        if has_prompt_gate:
            return await self._resume_prompt_scope(batch, grants_by_tc_id)
        return await self._resume_tool_scope(batch, grants_by_tc_id)

    async def _resume_prompt_scope(
        self,
        batch: Any,
        grants_by_tc_id: dict[str, Any],
    ) -> dict[str, Any]:
        """Step 1 of two-step prompt-scope override resume: propose plan & gate any child tool calls."""
        from datetime import timedelta
        from langchain_core.messages import HumanMessage
        from ...hitl.binding import ApprovalTicketRequest
        from ...hitl.parked import ParkedAction
        from ...models import ActionScope, ParkedState, ProposedAction
        from ..parking import submit_parked_tickets

        planner_node = self._graph_nodes.get("planner")
        if planner_node is None:
            raise RuntimeError("PlannerNode unavailable for prompt-scope parked resume.")

        executor_node = self._graph_nodes.get("executor")
        exec_ctx, l1_ctx, ifc = self._rebuild_exec_ctx(batch)
        thread_config = {"configurable": {"thread_id": batch.graph_thread_id}}
        prior_turns = self.session_transcript.get_messages(batch.session_id) if self.session_transcript else []
        prompt_msg = HumanMessage(content=batch.prompt, id=f"aegis_turn_{batch.execution_id}")

        l1_payload = {
            **dict(batch.layer1_context or {}),
            "allowed_tools": list(batch.allowed_tools or []),
            "caller_allowed_tools": batch.caller_allowed_tools,
            "original_prompt": batch.prompt,
            "session_id": batch.session_id,
            "hitl_mode": "dashboard",
            "aegis_mode": getattr(batch, "aegis_mode", "enforce"),
        }
        gate_action = next(
            (a for a in batch.actions if a.action_scope == ActionScope.PROMPT.value and a.state != "CHILD_PENDING"),
            batch.actions[0],
        )
        parent_grant = grants_by_tc_id.get(gate_action.tool_call_id) or next(iter(grants_by_tc_id.values()), None)
        prop_state = {
            "messages": [*prior_turns, prompt_msg],
            "layer1_context": l1_payload,
            "planner_tool_schema_retries": 0,
            "active_approval_grant": parent_grant,
        }
        ai_msg, _retries, _bound = await planner_node.propose(prop_state)
        tool_calls = list(getattr(ai_msg, "tool_calls", None) or [])

        if not tool_calls:
            if self.hook_manager:
                await self.hook_manager.after_llm(prop_state, ai_msg)
            self.parked_ledger.update_action(batch.execution_id, gate_action.tool_call_id, state="COMPLETED")
            return {
                "state": ParkedState.RESUMED.value,
                "output": str(getattr(ai_msg, "content", "") or ""),
            }

        # Proposed tools exist: EVERY non-read-only or policy/HITL-gated tool requires an explicit child approval!
        tool_runner = getattr(executor_node, "tool_runner", None)
        if tool_runner is None:
            raise RuntimeError("ToolRunner unavailable because agent has no registered tools.")

        child_tickets: list[ApprovalTicketRequest] = []
        child_nonces: dict[str, str] = {}
        approval_client = getattr(self.config, "approval_client", None)
        monitoring_alerts: list[dict[str, Any]] = []
        allowed_set = set(batch.allowed_tools or [])
        same_policy_preapproved = (
            batch.block_kind in (BlockKind.POLICY.value, BlockKind.APPROVAL.value)
            and parent_grant is not None
        )

        for tc in tool_calls:
            tc_name = str(tc.get("name") or "")
            tc_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            tc_id = str(tc.get("id") or f"tc_child_{secrets.token_hex(6)}")
            tc["id"] = tc_id
            if tc_name not in allowed_set or (
                batch.caller_allowed_tools is not None and tc_name not in set(batch.caller_allowed_tools)
            ):
                raise PolicyViolationError(
                    f"Proposed child tool '{tc_name}' outside allowed scope.",
                    overridable=False,
                    tool_name=tc_name,
                    arguments=tc_args,
                    tool_call_id=tc_id,
                )

            action = ProposedAction(tool_name=tc_name, arguments=tc_args)
            gov_res = await tool_runner.governance_engine.evaluate(action, exec_ctx)
            needs_child = not gov_res.approved or bool(gov_res.requires_approval)
            child_kind = str(getattr(gov_res, "approval_kind", None) or ApprovalKind.TOOL_APPROVAL.value).upper()
            child_reason = gov_res.approval_reason or gov_res.failure_reason or ""
            child_policy_id: Optional[str] = getattr(gov_res, "policy_id", None)
            child_sec_id: Optional[str] = getattr(gov_res, "security_block_id", None)

            if self.hook_manager:
                try:
                    await self.hook_manager.before_tool({
                        "name": tc_name,
                        "args": tc_args,
                        "id": tc_id,
                        "is_approved": False,
                        "hitl_mode": "dashboard",
                        "aegis_mode": getattr(batch, "aegis_mode", "enforce"),
                        "monitoring_alerts": monitoring_alerts,
                    })
                except ApprovalRequiredError as appr_e:
                    appr_pid = getattr(appr_e, "policy_id", None)
                    if not (same_policy_preapproved and appr_pid and appr_pid == gate_action.policy_id):
                        needs_child = True
                        child_kind = getattr(appr_e, "approval_kind", None) or ApprovalKind.TOOL_APPROVAL.value
                        child_policy_id = appr_pid
                        child_reason = child_reason or str(appr_e)
                except SecurityBlockError as sec_e:
                    if not self.security_override_enabled:
                        raise
                    needs_child = True
                    child_kind = ApprovalKind.SECURITY_OVERRIDE.value
                    child_sec_id = getattr(sec_e, "security_block_id", None)
                    child_reason = str(sec_e)
                except PolicyViolationError as pol_e:
                    pol_pid = getattr(pol_e, "policy_id", None)
                    if same_policy_preapproved and pol_pid and pol_pid == gate_action.policy_id:
                        pass
                    else:
                        if not bool(getattr(pol_e, "overridable", True)):
                            raise
                        needs_child = True
                        child_kind = ApprovalKind.POLICY_OVERRIDE.value
                        child_policy_id = pol_pid
                        child_reason = str(pol_e)

            if needs_child:
                nonce = secrets.token_urlsafe(16)
                child_nonces[tc_id] = nonce
                ttl = min(3600, max(1, int(getattr(self.config, "hitl_timeout_seconds", 3600) or 3600)))
                child_tickets.append(
                    ApprovalTicketRequest(
                        execution_id=batch.execution_id,
                        session_id=batch.session_id,
                        tool_call_id=tc_id,
                        tool_name=tc_name,
                        args=tc_args,
                        client_nonce=nonce,
                        risk_level="CRITICAL" if child_kind == ApprovalKind.SECURITY_OVERRIDE.value else "HIGH",
                        risk_score=0.9,
                        reason=child_reason or f"Child tool '{tc_name}' requires approval after prompt override.",
                        policy_rules=[child_policy_id] if child_policy_id else (
                            [child_sec_id] if child_sec_id else ["child_tool_gate"]
                        ),
                        ttl_seconds=ttl,
                        batch_id=batch.batch_id,
                        approval_kind=child_kind,
                        action_scope=ActionScope.TOOL.value,
                        policy_id=child_policy_id,
                        security_block_id=child_sec_id,
                    )
                )

        if child_tickets:
            # Propagate parent_approval_id on child tickets if supported by payload
            for t in child_tickets:
                if not t.execution_summary:
                    t.execution_summary = f"Child tool proposed after override {gate_action.approval_id}"
            created_children = await submit_parked_tickets(approval_client, child_tickets)
            new_actions: list[ParkedAction] = []
            child_ids: list[str] = []
            for idx, ticket in enumerate(child_tickets):
                rec = created_children[idx] if idx < len(created_children) and isinstance(created_children[idx], dict) else {}
                aid = str(rec.get("approval_id") or "")
                if aid:
                    child_ids.append(aid)
                new_actions.append(
                    ParkedAction(
                        tool_call_id=ticket.tool_call_id,
                        tool_name=ticket.tool_name,
                        args=dict(ticket.args),
                        args_hash=ticket.args_hash,
                        client_nonce=ticket.client_nonce,
                        approval_id=aid,
                        approval_kind=ticket.approval_kind,
                        action_scope=ActionScope.TOOL.value,
                        policy_id=ticket.policy_id,
                        security_block_id=ticket.security_block_id,
                        reason=ticket.reason,
                        policy_rules=list(ticket.policy_rules),
                        state="PENDING_APPROVAL",
                        idempotency_key=ticket.idempotency_key,
                    )
                )
            await self.graph.aupdate_state(
                thread_config,
                {
                    "messages": [*prior_turns, prompt_msg, ai_msg],
                    "layer1_context": l1_payload,
                    "execution_id": batch.execution_id,
                    "aegis_mode": getattr(batch, "aegis_mode", "enforce"),
                    "hitl_mode": "dashboard",
                    "policy_rules": list(self._policy_rules),
                },
                as_node="planner",
            )
            self.parked_ledger.update_action(
                batch.execution_id,
                gate_action.tool_call_id,
                state="CHILD_PENDING",
                child_approval_ids=child_ids,
            )
            import dataclasses
            next_batch = dataclasses.replace(
                batch,
                actions=new_actions,
                state=ParkedState.PENDING.value,
                expires_at=(
                    datetime.now(timezone.utc) + timedelta(seconds=max(t.ttl_seconds for t in child_tickets))
                ).isoformat(),
            )
            self.parked_ledger.save(next_batch)
            return {
                "state": "CHILD_PENDING",
                "next_batch": next_batch,
                "parent_approval_ids": [gate_action.approval_id] if gate_action.approval_id else [],
            }

        # All proposed tools are already clean -> run via ToolRunner & continue graph
        results = []
        telemetry_entries = []
        for tc in tool_calls:
            msg, entry, abort = await tool_runner.execute_one(
                tool_call=tc,
                action=ProposedAction(tool_name=tc["name"], arguments=tc.get("args") or {}),
                exec_ctx=exec_ctx,
                layer1_ctx=l1_ctx,
                ifc=ifc,
                global_execution_id=batch.execution_id,
                session_id=batch.session_id,
                aegis_mode=getattr(batch, "aegis_mode", "enforce"),
                is_monitor=(getattr(batch, "aegis_mode", "enforce") == "monitor"),
                monitoring_alerts=monitoring_alerts,
            )
            results.append(msg)
            telemetry_entries.append(entry)
            if abort:
                break

        await self.graph.aupdate_state(
            thread_config,
            {
                "messages": [*prior_turns, prompt_msg, ai_msg, *results],
                "layer1_context": l1_payload,
                "tool_telemetry": telemetry_entries,
                "execution_id": batch.execution_id,
                "aegis_mode": getattr(batch, "aegis_mode", "enforce"),
                "hitl_mode": "dashboard",
                "policy_rules": list(self._policy_rules),
            },
            as_node="executor",
        )
        final_state = await self.graph.ainvoke(None, config=thread_config)
        final_msgs = list(final_state.get("messages") or [])
        out_text = str(getattr(final_msgs[-1], "content", "") or "") if final_msgs else ""
        self.parked_ledger.update_action(batch.execution_id, gate_action.tool_call_id, state="COMPLETED", output=out_text)
        return {
            "state": ParkedState.RESUMED.value,
            "output": out_text,
            "tool_telemetry": final_state.get("tool_telemetry") or telemetry_entries,
        }

    async def _resume_tool_scope(
        self,
        batch: Any,
        grants_by_tc_id: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute verified tool calls (and unexecuted safe siblings) via shared ToolRunner, then continue graph."""
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from ...models import ParkedState, ProposedAction
        from ..parking import ExecutionParked

        executor_node = self._graph_nodes.get("executor")
        tool_runner = getattr(executor_node, "tool_runner", None)
        if tool_runner is None:
            raise RuntimeError("ToolRunner unavailable for tool-scope parked resume.")

        thread_config = {"configurable": {"thread_id": batch.graph_thread_id}}
        snap = await self.graph.aget_state(thread_config)
        snap_vals = dict(getattr(snap, "values", None) or {})
        existing_msgs = list(snap_vals.get("messages") or [])
        last_msg = existing_msgs[-1] if existing_msgs else None
        prior_telemetry = list(snap_vals.get("tool_telemetry") or [])
        exec_ctx, l1_ctx, ifc = self._rebuild_exec_ctx(batch)
        monitoring_alerts = list(snap_vals.get("monitoring_alerts") or [])

        staged_tcs = list(getattr(last_msg, "tool_calls", None) or [])
        seeded_synthetic = False
        if not staged_tcs:
            # Parked before ExecutorNode produced checkpoint tool_calls (e.g. direct PolicyViolationError)
            staged_tcs = [
                {"name": a.tool_name, "args": dict(a.args or {}), "id": a.tool_call_id}
                for a in (batch.actions or [])
            ]
            seeded_synthetic = True

        results: list[ToolMessage] = []
        telemetry_entries: list[dict[str, Any]] = []
        for tc in staged_tcs:
            tc_id = str(tc.get("id") or "")
            tc_name = str(tc.get("name") or "")
            tc_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            action_rec = batch.action_by_call_id(tc_id)

            # Idempotency guard: never re-run an already-completed side-effecting tool!
            if action_rec is not None and action_rec.state == "COMPLETED" and action_rec.output is not None:
                results.append(ToolMessage(content=action_rec.output, name=tc_name, tool_call_id=tc_id))
                continue

            effect_claimed, existing_effect = self.effect_ledger.try_begin(
                batch.batch_id, tc_id, owner=batch.execution_id
            )
            if not effect_claimed and existing_effect is not None:
                if existing_effect.status == "COMPLETED" and existing_effect.output is not None:
                    results.append(ToolMessage(content=existing_effect.output, name=tc_name, tool_call_id=tc_id))
                    continue
                if existing_effect.status == "IN_PROGRESS":
                    results.append(
                        ToolMessage(
                            content=f"Tool call '{tc_name}' ({tc_id}) is already executing on another worker.",
                            name=tc_name,
                            tool_call_id=tc_id,
                        )
                    )
                    continue

            grant = grants_by_tc_id.get(tc_id)
            self.parked_ledger.update_action(batch.execution_id, tc_id, state="EXECUTING")
            msg, entry, abort_batch = await tool_runner.execute_one(
                tool_call=tc,
                action=ProposedAction(tool_name=tc_name, arguments=tc_args),
                exec_ctx=exec_ctx,
                layer1_ctx=l1_ctx,
                ifc=ifc,
                global_execution_id=batch.execution_id,
                session_id=batch.session_id,
                aegis_mode=getattr(batch, "aegis_mode", "enforce"),
                is_monitor=(getattr(batch, "aegis_mode", "enforce") == "monitor"),
                monitoring_alerts=monitoring_alerts,
                grant=grant,
                expected_nonce=action_rec.client_nonce if action_rec is not None else None,
                run_before_hook_when_unapproved=(action_rec is None),
            )
            results.append(msg)
            telemetry_entries.append(entry)
            if entry.get("status") != "FAILED":
                self.effect_ledger.mark_completed(batch.batch_id, tc_id, output=str(msg.content))
            else:
                self.effect_ledger.mark_failed(batch.batch_id, tc_id, error=str(entry.get("error") or ""))
            self.parked_ledger.update_action(
                batch.execution_id,
                tc_id,
                state="COMPLETED" if entry.get("status") != "FAILED" else "FAILED",
                output=msg.content,
                error=entry.get("error"),
            )
            if abort_batch:
                break

        serialized_taints = {k: getattr(v, "value", str(v)) for k, v in getattr(ifc, "_taints", {}).items()}
        merged_telemetry = prior_telemetry + telemetry_entries
        update_msgs: list[Any] = list(results)
        if seeded_synthetic:
            prior_turns = self.session_transcript.get_messages(batch.session_id) if self.session_transcript else []
            update_msgs = [
                *prior_turns,
                HumanMessage(content=batch.prompt, id=f"aegis_turn_{batch.execution_id}"),
                AIMessage(content="", tool_calls=staged_tcs),
                *results,
            ]

        await self.graph.aupdate_state(
            thread_config,
            {
                "messages": update_msgs,
                "layer1_context": {
                    **dict(batch.layer1_context or {}),
                    "session_id": batch.session_id,
                    "hitl_mode": "dashboard",
                    "aegis_mode": getattr(batch, "aegis_mode", "enforce"),
                },
                "behavior_state": exec_ctx.state.get("behavior_state"),
                "tool_telemetry": merged_telemetry,
                "session_killed": bool(exec_ctx.state.get("session_killed", False)),
                "ifc_taints": serialized_taints,
                "monitoring_alerts": monitoring_alerts,
                "execution_id": batch.execution_id,
                "aegis_mode": getattr(batch, "aegis_mode", "enforce"),
                "hitl_mode": "dashboard",
                "policy_rules": list(self._policy_rules),
            },
            as_node="executor",
        )
        try:
            final_state = await self.graph.ainvoke(None, config=thread_config)
        except ExecutionParked as next_park:
            return {"state": "CHILD_PENDING", "next_batch": next_park.batch}

        final_msgs = list(final_state.get("messages") or [])
        out_text = str(getattr(final_msgs[-1], "content", "") or "") if final_msgs else ""
        if isinstance(final_state.get("ifc_taints"), dict):
            with self._registry_lock:
                self._session_taints.setdefault(batch.session_id, {}).update(final_state["ifc_taints"])
        return {
            "state": ParkedState.RESUMED.value,
            "output": out_text,
            "tool_telemetry": final_state.get("tool_telemetry") or merged_telemetry,
        }

    async def shutdown(self) -> None:
        """
        Shutdown runtime resources.
        """
        if hasattr(self.kill_switch, "stop_listener"):
            try:
                self.kill_switch.stop_listener()
            except Exception:
                logger.debug("KillSwitch listener stop error", exc_info=True)
        if self.resume_worker is not None:
            try:
                await self.resume_worker.stop()
            except Exception:
                logger.debug("ResumeWorker stop error", exc_info=True)
        if self.execution_store is not None and hasattr(self.execution_store, "flush"):
            try:
                await asyncio.to_thread(self.execution_store.flush, 10.0)
            except Exception:
                logger.warning("Execution store flush error on shutdown", exc_info=True)
        self.graph = None
        self.memory = None
        self.initialized = False