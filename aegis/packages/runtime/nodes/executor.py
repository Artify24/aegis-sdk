from __future__ import annotations
from typing import Sequence, Any, Optional
import logging
import uuid
from datetime import datetime, timezone
import secrets

from langchain_core.tools import BaseTool
from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from ..kernel.state import State

from ...hitl.binding import ApprovalGrant, ApprovalTicketRequest
from ...models import ProposedAction, GovernanceResult
from ...layers.layer2.engine import GovernanceEngine
from ...policy.base import (
    ApprovalDeniedError,
    ApprovalRequiredError,
    ApprovalUnavailableError,
    PolicyViolationError,
    SessionKilledException,
)
from ...governance.ifc import IFCContext, TaintLevel

from ..events.bus import RuntimeEventBus
from ..managers.registry import ToolRegistry
from ..managers.executor import ToolExecutor
from ..managers.retry import RetryManager
from ..managers.timeout import TimeoutManager
from ..managers.normalizer import ResultNormalizer
from ..hooks.base import HookManager
from ...context import ExecutionContext

logger = logging.getLogger(__name__)

class ExecutorNode:
    """
    The Executor node bridges Layer 2 and Layer 3.
    It takes tool calls from the Planner, proposes them to the Layer 2 Governance Engine,
    and if approved, executes them securely via Layer 3 Runtime Managers.
    """
    def __init__(
        self,
        tools: Sequence[BaseTool],
        event_bus: RuntimeEventBus = None,
        hook_manager: HookManager = None,
        timeout_seconds: int = 30,
        budget_manager=None,
        *,
        hitl_mode: str = "chat",
        hitl_timeout_seconds: float = 3600.0,
        hitl_poll_interval_seconds: float = 1.0,
        approval_client: Any = None,
        approval_public_keys: Optional[dict[str, str]] = None,
        parking_enabled: Optional[bool] = None,
        security_override_enabled: Optional[bool] = None,
        parked_ledger: Any = None,
        brain: Any = None,
    ):
        self.event_bus = event_bus
        self.hook_manager = hook_manager
        self.hitl_mode = str(hitl_mode or "chat").strip().lower()
        self.hitl_timeout_seconds = float(hitl_timeout_seconds)
        self.hitl_poll_interval_seconds = float(hitl_poll_interval_seconds)
        self.approval_client = approval_client
        self.approval_public_keys = dict(approval_public_keys) if approval_public_keys is not None else None
        from ...config import env_flag
        self.parking_enabled = (
            bool(parking_enabled)
            if parking_enabled is not None
            else env_flag("AEGIS_PARKING_ENABLED", True)
        )
        self.security_override_enabled = (
            bool(security_override_enabled)
            if security_override_enabled is not None
            else env_flag("AEGIS_SECURITY_OVERRIDE_ENABLED", True)
        )
        self.parked_ledger = parked_ledger

        # Layer 2
        self.governance_engine = GovernanceEngine()

        # Session budget enforcement (None = unlimited)
        self.budget_manager = budget_manager
        
        # Layer 3 Managers (Fully Integrated Architecture)
        self.registry = ToolRegistry()
        for tool in tools:
            # We assume tools might not have strongly-typed metadata yet at this level,
            # so the registry uses extraction fallback.
            self.registry.register_tool(tool)
            
        self.executor = ToolExecutor(self.registry)
        self.retry_manager = RetryManager()
        self.timeout_manager = TimeoutManager()
        self.normalizer = ResultNormalizer(brain=brain)
        
        self.default_timeout = timeout_seconds
        from ..tool_runner import ToolRunner
        self.tool_runner = ToolRunner(
            registry=self.registry,
            executor=self.executor,
            retry_manager=self.retry_manager,
            timeout_manager=self.timeout_manager,
            normalizer=self.normalizer,
            governance_engine=self.governance_engine,
            hook_manager=self.hook_manager,
            event_bus=self.event_bus,
            budget_manager=self.budget_manager,
            approval_public_keys=self.approval_public_keys,
            hitl_mode=self.hitl_mode,
        )

    async def __call__(self, state: State, config: Optional[RunnableConfig] = None):
        messages = state.get("messages", []) if isinstance(state, dict) else getattr(state, "messages", [])
        last_message = messages[-1] if messages else None
        
        if not last_message or not hasattr(last_message, "tool_calls") or not last_message.tool_calls:
            return {"messages": []}
            
        # Context Reconstruction
        import dataclasses
        from ...context import Layer1Context
        from ...models import AgentRequest
        from ..events.models import KillSwitchActivated

        raw_layer1 = state.get("layer1_context", {}) if isinstance(state, dict) else getattr(state, "layer1_context", {})
        layer1_dict = raw_layer1 if isinstance(raw_layer1, dict) else {}
        if isinstance(raw_layer1, Layer1Context):
            layer1_ctx = raw_layer1
        elif layer1_dict:
            valid_fields = {f.name for f in dataclasses.fields(Layer1Context)}
            layer1_ctx = Layer1Context(**{k: v for k, v in layer1_dict.items() if k in valid_fields})
        else:
            layer1_ctx = Layer1Context()

        from ...config import normalize_aegis_mode
        state_dict = dict(state) if isinstance(state, dict) else (state.model_dump() if hasattr(state, "model_dump") else dict(state))
        aegis_mode = normalize_aegis_mode(state_dict.get("aegis_mode") or layer1_dict.get("aegis_mode", "enforce"))
        is_monitor = (aegis_mode == "monitor")
        monitoring_alerts = list(state_dict.get("monitoring_alerts") or [])

        # Reconstruct IFC context and merge any persisted taint map
        ifc = state_dict.get("ifc")
        if not isinstance(ifc, IFCContext):
            ifc = IFCContext()
            for k, v in (state_dict.get("ifc_taints") or {}).items():
                try:
                    ifc.tag(k, TaintLevel(v))
                except Exception:
                    ifc.tag(k, TaintLevel.UNTRUSTED)
            state_dict["ifc"] = ifc

        behavior_state = state.get("behavior_state") if isinstance(state, dict) else getattr(state, "behavior_state", None)
        if behavior_state:
            state_dict["behavior_state"] = behavior_state

        user_prompt_summary = ""
        for _msg in reversed(messages):
            if getattr(_msg, "type", None) == "human" or _msg.__class__.__name__ == "HumanMessage":
                user_prompt_summary = str(getattr(_msg, "content", "") or "").strip()[:300]
                if user_prompt_summary:
                    break

        caller_allowed = layer1_dict.get("caller_allowed_tools")
        exec_ctx = ExecutionContext(
            request=AgentRequest(
                prompt=user_prompt_summary,
                metadata={
                    "allowed_tools": caller_allowed if caller_allowed is not None else layer1_ctx.allowed_tools,
                    "caller_allowed_tools": caller_allowed,
                    "aegis_mode": aegis_mode,
                }
            ),
            layer1=layer1_ctx,
            state=state_dict,
            metadata={
                "aegis_mode": aegis_mode,
                "allowed_tools": caller_allowed if caller_allowed is not None else layer1_ctx.allowed_tools,
                "caller_allowed_tools": caller_allowed,
            },
        )

        results = []
        telemetry_entries = []
        global_execution_id = str(state_dict.get("execution_id") or uuid.uuid4())
        session_id = str(
            layer1_dict.get("session_id")
            or ((config or {}).get("configurable") or {}).get("thread_id")
            or global_execution_id
        )
        exec_ctx.execution_id = global_execution_id
        policy_rules = list(state_dict.get("policy_rules") or [])
        deferred_reasons = list(layer1_dict.get("deferred_dashboard_approvals") or [])
        deferred_policy_blocks = list(layer1_dict.get("deferred_policy_blocks") or [])
        step_batch_id = f"batch_{uuid.uuid4().hex[:16]}"
        _READ_ONLY_INTENTS = {"EMAIL_READ", "DATABASE_READ", "FILE_READ", "WEB_SEARCH", "FINANCIAL_READ"}

        # Invariant 1: Check if session was already terminated
        if state_dict.get("session_killed") or layer1_ctx.session_killed:
            logger.critical("[ExecutorNode] Attempted tool execution on a terminated session!")
            raise SessionKilledException("Execution halted: Session was terminated by Aegis KillSwitch.")

        # Phase A — Pre-check EVERY proposed tool call in this step before executing ANY.
        # Guarantees zero partial execution if a batch item fails governance or is denied.
        staged_calls: list[dict[str, Any]] = []
        pending_tickets: list[ApprovalTicketRequest] = []
        pending_nonces: dict[str, str] = {}

        for tool_call in last_message.tool_calls:
            tool_name = tool_call["name"]
            tool_args = tool_call["args"]
            tool_call_id = tool_call["id"]
            action = ProposedAction(tool_name=tool_name, arguments=tool_args)

            if self.budget_manager is not None and hasattr(self.budget_manager, "violation_for"):
                existing_bv = self.budget_manager.violation_for(session_id)
                if existing_bv:
                    reason = f"Budget exceeded: {existing_bv}"
                    logger.critical(f"[ExecutorNode] {reason}")
                    if self.event_bus:
                        await self.event_bus.publish(KillSwitchActivated(
                            source="Budget", reason=reason, metadata={"session_id": session_id},
                        ))
                    layer1_ctx.session_killed = True
                    exec_ctx.state["session_killed"] = True
                    results.append(ToolMessage(content=f"Execution blocked: {reason}", name=tool_name, tool_call_id=tool_call_id))
                    telemetry_entries.append({
                        "tool_call_id": tool_call_id,
                        "tool": tool_name,
                        "category": self._infer_category(tool_name),
                        "status": "KILLED",
                        "started_at": datetime.now(timezone.utc).isoformat(),
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "duration_ms": 0.0,
                        "retry_count": 0,
                        "input_summary": self._summarize_input(tool_name, tool_args),
                        "output_summary": reason,
                        "error": reason,
                    })
                    staged_calls.clear()
                    pending_tickets.clear()
                    break

            allowed = layer1_ctx.allowed_tools if layer1_ctx.allowed_tools is not None else []
            outside_caller = caller_allowed is not None and tool_name not in caller_allowed
            scope_needs_override = False
            scope_reason = ""
            if outside_caller or (
                tool_name not in allowed
                and not (not is_monitor and self.hitl_mode == "dashboard" and self.parking_enabled)
            ):
                reason = (
                    f"Caller scope restriction: Tool '{tool_name}' is outside allowed_tools={list(caller_allowed)}"
                    if outside_caller
                    else f"Tool-scope violation: Tool '{tool_name}' is not in authorized list {allowed}"
                )
                logger.critical(f"[ExecutorNode] {reason}")
                if is_monitor:
                    monitoring_alerts.append({"layer": "layer2_scope", "type": "ToolScopeViolation", "reason": reason})
                else:
                    if self.event_bus:
                        await self.event_bus.publish(KillSwitchActivated(
                            source="ToolScopeInvariantGuard",
                            reason=reason,
                            metadata={"session_id": session_id},
                        ))
                    layer1_ctx.session_killed = True
                    exec_ctx.state["session_killed"] = True
                    blocked_content = f"Execution blocked: {reason}"
                    results.append(ToolMessage(content=blocked_content, name=tool_name, tool_call_id=tool_call_id))
                    telemetry_entries.append({
                        "tool_call_id": tool_call_id,
                        "tool": tool_name,
                        "category": self._infer_category(tool_name),
                        "status": "KILLED",
                        "started_at": datetime.now(timezone.utc).isoformat(),
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "duration_ms": 0.0,
                        "retry_count": 0,
                        "input_summary": self._summarize_input(tool_name, tool_args),
                        "output_summary": blocked_content,
                        "error": reason,
                    })
                    staged_calls.clear()
                    pending_tickets.clear()
                    break
            elif tool_name not in allowed:
                scope_needs_override = True
                scope_reason = f"Tool-scope violation: Tool '{tool_name}' is not in authorized list {allowed}"

            gov_result: GovernanceResult = await self.governance_engine.evaluate(action, exec_ctx)
            from ...policy.base import SecurityBlockError
            from ...models import ApprovalKind

            needs_approval = bool(gov_result.requires_approval) or scope_needs_override
            approval_reason = gov_result.approval_reason or scope_reason or ""
            raw_kind = getattr(gov_result, "approval_kind", None)
            if raw_kind is not None:
                # Handle enum members, enum classes, strings, etc.
                if hasattr(raw_kind, "value"):
                    approval_kind = str(raw_kind.value).upper()
                else:
                    approval_kind = str(raw_kind).upper()
                    # If it looks like an enum member name (contains '.'), extract the last part
                    if "." in approval_kind:
                        approval_kind = approval_kind.split(".")[-1].upper()
            else:
                approval_kind = ("POLICY_OVERRIDE" if scope_needs_override else "TOOL_APPROVAL").upper()
            approval_policy_id: Optional[str] = getattr(gov_result, "policy_id", None) or (
                "pol_tool_scope" if scope_needs_override else None
            )
            approval_security_block_id: Optional[str] = getattr(gov_result, "security_block_id", None)

            if not gov_result.approved and not gov_result.requires_approval:
                if is_monitor:
                    monitoring_alerts.append({
                        "layer": "layer2_governance",
                        "type": gov_result.failed_validator or "GovernanceViolation",
                        "reason": gov_result.failure_reason or "Governance check flagged violation",
                    })
                elif (
                    self.hitl_mode == "dashboard"
                    and self.parking_enabled
                    and (approval_kind != "SECURITY_OVERRIDE" or self.security_override_enabled)
                ):
                    needs_approval = True
                    if approval_kind not in ("TOOL_APPROVAL", "POLICY_OVERRIDE", "SECURITY_OVERRIDE"):
                        approval_kind = "POLICY_OVERRIDE"
                    approval_reason = gov_result.failure_reason or "Blocked by Layer 2 Governance."
                else:
                    blocked_content = f"Execution blocked by Layer 2 Governance. Reason: {gov_result.failure_reason}"
                    results.append(ToolMessage(content=blocked_content, name=tool_name, tool_call_id=tool_call_id))
                    telemetry_entries.append({
                        "tool_call_id": tool_call_id,
                        "tool": tool_name,
                        "category": self._infer_category(tool_name),
                        "status": "BLOCKED",
                        "started_at": datetime.now(timezone.utc).isoformat(),
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "duration_ms": 0.0,
                        "retry_count": 0,
                        "input_summary": self._summarize_input(tool_name, tool_args),
                        "output_summary": f"Blocked by governance: {gov_result.failure_reason}",
                        "error": gov_result.failure_reason,
                    })
                    continue

            if self.hook_manager:
                pre_approved = bool(getattr(layer1_ctx, "is_approved", False)) if self.hitl_mode == "chat" else False
                try:
                    await self.hook_manager.before_tool({
                        "name": tool_name,
                        "args": tool_args,
                        "id": tool_call_id,
                        "is_approved": pre_approved,
                        "hitl_mode": self.hitl_mode,
                        "aegis_mode": aegis_mode,
                        "monitoring_alerts": monitoring_alerts,
                    })
                except ApprovalRequiredError as appr_exc:
                    needs_approval = True
                    approval_kind = getattr(appr_exc, "approval_kind", None) or "TOOL_APPROVAL"
                    approval_policy_id = getattr(appr_exc, "policy_id", None)
                    if not approval_reason:
                        approval_reason = str(appr_exc)
                except SecurityBlockError as sec_exc:
                    if (
                        self.hitl_mode == "dashboard"
                        and self.parking_enabled
                        and self.security_override_enabled
                        and not is_monitor
                    ):
                        needs_approval = True
                        approval_kind = "SECURITY_OVERRIDE"
                        approval_security_block_id = getattr(sec_exc, "security_block_id", None)
                        approval_reason = str(sec_exc)
                    else:
                        raise
                except PolicyViolationError as pol_exc:
                    if (
                        self.hitl_mode == "dashboard"
                        and self.parking_enabled
                        and bool(getattr(pol_exc, "overridable", True))
                        and not is_monitor
                    ):
                        needs_approval = True
                        approval_kind = "POLICY_OVERRIDE"
                        approval_policy_id = getattr(pol_exc, "policy_id", None)
                        approval_reason = str(pol_exc)
                    else:
                        raise
                except Exception as hook_err:
                    logger.warning("before_tool hook error for %s: %s", tool_name, hook_err, exc_info=True)
                    if is_monitor:
                        monitoring_alerts.append({
                            "layer": "layer2_tool",
                            "type": type(hook_err).__name__,
                            "reason": str(hook_err),
                        })
                    else:
                        raise PolicyViolationError(
                            f"Tool '{tool_name}' blocked due to before_tool hook error: {hook_err}"
                        )

            from ...policy.tool_semantics import ToolSemantics, classify_tool

            tool_sem = classify_tool(tool_name, tool_args if isinstance(tool_args, dict) else {})
            is_read_only_tool = tool_sem == ToolSemantics.READ_ONLY

            risk_upper = str(layer1_ctx.risk_level or "LOW").upper()
            intent_now = str(layer1_ctx.intent or "")
            is_high_risk = (
                (risk_upper in ("HIGH", "CRITICAL") or layer1_ctx.execution_recommendation == "require_human_approval")
                and intent_now not in _READ_ONLY_INTENTS
                and not is_read_only_tool
            )
            if not needs_approval and self.hitl_mode in ("dashboard", "off") and deferred_policy_blocks and not is_monitor:
                for pblk in deferred_policy_blocks:
                    if is_read_only_tool and pblk.get("read_only_exempt"):
                        continue
                    if pblk.get("block_kind") == "APPROVAL":
                        needs_approval = True
                        approval_kind = "TOOL_APPROVAL"
                        approval_policy_id = pblk.get("policy_id")
                        approval_reason = approval_reason or str(pblk.get("reason") or "")
                    elif self.hitl_mode == "dashboard" and self.parking_enabled and pblk.get("overridable", True):
                        needs_approval = True
                        approval_kind = "POLICY_OVERRIDE"
                        approval_policy_id = pblk.get("policy_id")
                        approval_reason = approval_reason or str(pblk.get("reason") or "Policy violation requires explicit override.")
                        break
                    else:
                        raise PolicyViolationError(
                            str(pblk.get("reason") or "Policy violation blocked execution."),
                            policy_id=pblk.get("policy_id"),
                            overridable=bool(pblk.get("overridable", True)),
                            tool_name=tool_name,
                            arguments=tool_args if isinstance(tool_args, dict) else {},
                            tool_call_id=tool_call_id,
                        )

            if not needs_approval and self.hitl_mode in ("dashboard", "off") and (
                is_high_risk or (deferred_reasons and not is_read_only_tool)
            ):
                needs_approval = True
                approval_kind = "TOOL_APPROVAL"
                approval_reason = (
                    deferred_reasons[0]
                    if deferred_reasons
                    else f"High-risk operation ({intent_now or risk_upper}) requires human approval."
                )

            if needs_approval and not is_monitor:
                if self.hitl_mode == "off":
                    raise ApprovalDeniedError(
                        f"Tool '{tool_name}' requires approval, but hitl_mode='off' denies execution."
                    )
                if self.hitl_mode == "dashboard":
                    nonce = secrets.token_urlsafe(16)
                    pending_nonces[tool_call_id] = nonce
                    raw_ttl = min(3600, max(1, int(self.hitl_timeout_seconds or 3600)))
                    ticket_rules = list(policy_rules)
                    if approval_policy_id and approval_policy_id not in ticket_rules:
                        ticket_rules.append(approval_policy_id)
                    if approval_security_block_id and approval_security_block_id not in ticket_rules:
                        ticket_rules.append(approval_security_block_id)
                    pending_tickets.append(
                        ApprovalTicketRequest(
                            execution_id=global_execution_id,
                            session_id=session_id,
                            tool_call_id=tool_call_id,
                            tool_name=tool_name,
                            args=tool_args if isinstance(tool_args, dict) else {},
                            client_nonce=nonce,
                            risk_level="CRITICAL" if approval_kind == "SECURITY_OVERRIDE" else (
                                risk_upper if risk_upper in ("LOW", "MEDIUM", "HIGH", "CRITICAL") else "HIGH"
                            ),
                            risk_score=float(layer1_ctx.risk_score or 0.8),
                            reason=approval_reason or f"Dashboard approval required for '{tool_name}'.",
                            policy_rules=ticket_rules,
                            ttl_seconds=raw_ttl,
                            batch_id=step_batch_id,
                            approval_kind=approval_kind,
                            action_scope="TOOL",
                            policy_id=approval_policy_id,
                            security_block_id=approval_security_block_id,
                            execution_summary=str(getattr(exec_ctx.request, "prompt", "") or "").strip()[:300] or None,
                        )
                    )
                elif self.hitl_mode == "chat" and not getattr(layer1_ctx, "is_approved", False):
                    raise ApprovalRequiredError(
                        approval_reason or f"Tool '{tool_name}' requires human approval."
                    )

            staged_calls.append({
                "tool_call": tool_call,
                "action": action,
                "needs_approval": needs_approval,
            })

        # Phase B — Non-blocking batch parking OR inline wait BEFORE running ANY tool in staged_calls.
        grants_by_tc_id: dict[str, ApprovalGrant] = {}
        if pending_tickets and staged_calls:
            if self.approval_client is None:
                raise ApprovalUnavailableError(
                    "hitl_mode='dashboard' requires an active ApprovalClient (check backend_url and api_key)."
                )
            if self.hitl_mode == "dashboard" and self.parking_enabled:
                from datetime import timedelta
                from ...hitl.parked import ParkedAction, ParkedBatch
                from ...models import BlockKind, ParkedState
                from ..parking import ExecutionParked, submit_parked_tickets

                created_records = await submit_parked_tickets(self.approval_client, pending_tickets)
                records_by_tc: dict[str, dict[str, Any]] = {}
                for idx, ticket in enumerate(pending_tickets):
                    rec = (
                        created_records[idx]
                        if idx < len(created_records) and isinstance(created_records[idx], dict)
                        else {}
                    )
                    tc_key = str(rec.get("tool_call_id") or ticket.tool_call_id)
                    records_by_tc[tc_key] = rec

                actions: list[ParkedAction] = []
                batch_expires_at = ""
                has_sec_override = any(t.approval_kind == "SECURITY_OVERRIDE" for t in pending_tickets)
                has_pol_override = any(t.approval_kind == "POLICY_OVERRIDE" for t in pending_tickets)
                if has_sec_override:
                    batch_block_kind = BlockKind.SECURITY.value
                elif has_pol_override:
                    batch_block_kind = BlockKind.POLICY.value
                else:
                    batch_block_kind = BlockKind.APPROVAL.value

                for ticket in pending_tickets:
                    rec = records_by_tc.get(ticket.tool_call_id, {})
                    exp_at = str(rec.get("expires_at") or "")
                    if not exp_at:
                        exp_at = (
                            datetime.now(timezone.utc) + timedelta(seconds=max(1, int(ticket.ttl_seconds)))
                        ).isoformat()
                    if not batch_expires_at:
                        batch_expires_at = exp_at
                    # Defensively convert approval_kind to string value (handle enum members)
                    ak = ticket.approval_kind
                    if hasattr(ak, "value"):
                        ak = ak.value
                    actions.append(
                        ParkedAction(
                            tool_call_id=ticket.tool_call_id,
                            tool_name=ticket.tool_name,
                            args=dict(ticket.args) if isinstance(ticket.args, dict) else {},
                            args_hash=ticket.args_hash,
                            client_nonce=ticket.client_nonce,
                            approval_id=str(rec.get("approval_id") or ""),
                            approval_kind=str(ak),
                            action_scope=ticket.action_scope,
                            policy_id=ticket.policy_id,
                            security_block_id=ticket.security_block_id,
                            prompt_hash=ticket.prompt_hash,
                            reason=ticket.reason,
                            policy_rules=list(ticket.policy_rules),
                            state="PENDING_APPROVAL",
                            idempotency_key=ticket.idempotency_key,
                        )
                    )

                cfg_dict = (config or {}).get("configurable", {}) if isinstance(config, dict) else {}
                graph_thread_id = str(
                    cfg_dict.get("thread_id")
                    or state_dict.get("graph_thread_id")
                    or f"{session_id}:{global_execution_id}"
                )
                parked_batch = ParkedBatch(
                    batch_id=step_batch_id,
                    execution_id=global_execution_id,
                    session_id=session_id,
                    graph_thread_id=graph_thread_id,
                    checkpoint_ns=str(cfg_dict.get("checkpoint_ns") or ""),
                    prompt=str(layer1_dict.get("original_prompt") or state_dict.get("prompt") or ""),
                    block_kind=batch_block_kind,
                    park_reason="; ".join(t.reason for t in pending_tickets if t.reason) or "Execution requires approval.",
                    expires_at=batch_expires_at,
                    state=ParkedState.PENDING.value,
                    actions=actions,
                    layer1_context=dict(layer1_dict),
                    allowed_tools=list(allowed),
                    caller_allowed_tools=list(caller_allowed) if caller_allowed is not None else None,
                    aegis_mode=aegis_mode,
                )
                if self.parked_ledger is not None:
                    self.parked_ledger.save(parked_batch)
                raise ExecutionParked(parked_batch)

            grants_by_tc_id = await self.approval_client.request_and_wait_batch(
                pending_tickets,
                total_timeout_seconds=self.hitl_timeout_seconds,
                poll_interval_seconds=self.hitl_poll_interval_seconds,
            )

        # Phase C — Execute verified/approved tool calls via shared ToolRunner.
        for idx_item, item in enumerate(staged_calls):
            tool_call = item["tool_call"]
            action = item["action"]
            tc_id = tool_call["id"]
            grant = grants_by_tc_id.get(tc_id)
            expected_nonce = pending_nonces.get(tc_id)
            try:
                msg, entry, abort_batch = await self.tool_runner.execute_one(
                    tool_call=tool_call,
                    action=action,
                    exec_ctx=exec_ctx,
                    layer1_ctx=layer1_ctx,
                    ifc=ifc,
                    global_execution_id=global_execution_id,
                    session_id=session_id,
                    aegis_mode=aegis_mode,
                    is_monitor=is_monitor,
                    monitoring_alerts=monitoring_alerts,
                    grant=grant,
                    expected_nonce=expected_nonce,
                    run_before_hook_when_unapproved=False,
                )
            except (PolicyViolationError, SecurityBlockError) as post_exc:
                from ...policy.base import (
                    ApprovalIntegrityError,
                    ApprovalTimeoutError,
                )
                if isinstance(
                    post_exc,
                    (
                        ApprovalDeniedError,
                        ApprovalTimeoutError,
                        ApprovalIntegrityError,
                        ApprovalUnavailableError,
                        SessionKilledException,
                    ),
                ):
                    raise
                is_sec_exc = isinstance(post_exc, SecurityBlockError)
                can_park_post = (
                    not is_monitor
                    and self.hitl_mode == "dashboard"
                    and self.parking_enabled
                    and self.approval_client is not None
                    and (
                        (is_sec_exc and self.security_override_enabled)
                        or (not is_sec_exc and bool(getattr(post_exc, "overridable", True)))
                    )
                )
                if not can_park_post:
                    raise

                from datetime import timedelta
                from ...hitl.parked import ParkedAction, ParkedBatch
                from ...models import BlockKind, ParkedState
                from ..parking import ExecutionParked, submit_parked_tickets

                post_kind = (
                    "SECURITY_OVERRIDE"
                    if is_sec_exc
                    else str(
                        getattr(getattr(post_exc, "approval_kind", None), "value", None)
                        or getattr(post_exc, "approval_kind", None)
                        or "POLICY_OVERRIDE"
                    ).upper()
                )
                post_pol_id = getattr(post_exc, "policy_id", None)
                post_sec_id = getattr(post_exc, "security_block_id", None)
                nonce = secrets.token_urlsafe(16)
                raw_ttl = min(3600, max(1, int(self.hitl_timeout_seconds or 3600)))
                post_rules = list(policy_rules)
                if post_pol_id and post_pol_id not in post_rules:
                    post_rules.append(post_pol_id)
                if post_sec_id and post_sec_id not in post_rules:
                    post_rules.append(post_sec_id)

                t_name = str(tool_call.get("name") or action.tool_name)
                t_args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
                post_ticket = ApprovalTicketRequest(
                    execution_id=global_execution_id,
                    session_id=session_id,
                    tool_call_id=tc_id,
                    tool_name=t_name,
                    args=t_args,
                    client_nonce=nonce,
                    risk_level="CRITICAL" if post_kind == "SECURITY_OVERRIDE" else "HIGH",
                    risk_score=float(layer1_ctx.risk_score or 0.85),
                    reason=str(post_exc),
                    policy_rules=post_rules,
                    ttl_seconds=raw_ttl,
                    batch_id=step_batch_id,
                    approval_kind=post_kind,
                    action_scope="TOOL",
                    policy_id=post_pol_id,
                    security_block_id=post_sec_id,
                    execution_summary=str(getattr(exec_ctx.request, "prompt", "") or "").strip()[:300] or None,
                )
                created_recs = await submit_parked_tickets(self.approval_client, [post_ticket])
                rec = created_recs[0] if created_recs and isinstance(created_recs[0], dict) else {}
                exp_at = str(rec.get("expires_at") or "") or (
                    datetime.now(timezone.utc) + timedelta(seconds=raw_ttl)
                ).isoformat()

                parked_actions: list[ParkedAction] = []
                for done_idx in range(idx_item):
                    done_tc = staged_calls[done_idx]["tool_call"]
                    done_msg = results[done_idx] if done_idx < len(results) else None
                    done_name = str(done_tc.get("name") or "")
                    done_args = done_tc.get("args") if isinstance(done_tc.get("args"), dict) else {}
                    parked_actions.append(
                        ParkedAction(
                            tool_call_id=str(done_tc.get("id") or ""),
                            tool_name=done_name,
                            args=done_args,
                            args_hash="",
                            client_nonce="",
                            approval_id="",
                            state="COMPLETED",
                            output=str(getattr(done_msg, "content", "") or "") if done_msg is not None else "",
                        )
                    )
                parked_actions.append(
                    ParkedAction(
                        tool_call_id=tc_id,
                        tool_name=t_name,
                        args=t_args,
                        args_hash=post_ticket.args_hash,
                        client_nonce=nonce,
                        approval_id=str(rec.get("approval_id") or ""),
                        approval_kind=post_kind,
                        action_scope="TOOL",
                        policy_id=post_pol_id,
                        security_block_id=post_sec_id,
                        reason=str(post_exc),
                        policy_rules=post_rules,
                        state="PENDING_APPROVAL",
                        idempotency_key=post_ticket.idempotency_key,
                    )
                )
                cfg_dict = (config or {}).get("configurable", {}) if isinstance(config, dict) else {}
                graph_thread_id = str(
                    cfg_dict.get("thread_id")
                    or state_dict.get("graph_thread_id")
                    or f"{session_id}:{global_execution_id}"
                )
                parked_batch = ParkedBatch(
                    batch_id=step_batch_id,
                    execution_id=global_execution_id,
                    session_id=session_id,
                    graph_thread_id=graph_thread_id,
                    checkpoint_ns=str(cfg_dict.get("checkpoint_ns") or ""),
                    prompt=str(layer1_dict.get("original_prompt") or state_dict.get("prompt") or ""),
                    block_kind=BlockKind.SECURITY.value if is_sec_exc else BlockKind.POLICY.value,
                    park_reason=str(post_exc),
                    expires_at=exp_at,
                    state=ParkedState.PENDING.value,
                    actions=parked_actions,
                    layer1_context=dict(layer1_dict),
                    allowed_tools=list(allowed),
                    caller_allowed_tools=list(caller_allowed) if caller_allowed is not None else None,
                    aegis_mode=aegis_mode,
                )
                if self.parked_ledger is not None:
                    self.parked_ledger.save(parked_batch)
                raise ExecutionParked(parked_batch)

            results.append(msg)
            telemetry_entries.append(entry)
            if abort_batch:
                break

        # Merge telemetry with existing entries from prior iterations
        existing_telemetry = state.get("tool_telemetry", []) if isinstance(state, dict) else getattr(state, "tool_telemetry", [])
        merged_telemetry = list(existing_telemetry) + telemetry_entries
        serialized_taints = {k: getattr(v, "value", str(v)) for k, v in getattr(ifc, "_taints", {}).items()}

        return {
            "messages": results,
            "behavior_state": exec_ctx.state.get("behavior_state"),
            "tool_telemetry": merged_telemetry,
            "session_killed": bool(exec_ctx.state.get("session_killed", False)),
            "ifc_taints": serialized_taints,
            "monitoring_alerts": monitoring_alerts,
        }

    # â”€â”€ Helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @staticmethod
    def _infer_category(tool_name: str) -> str:
        from ..tool_runner import ToolRunner
        return ToolRunner.infer_category(tool_name)

    @staticmethod
    def _summarize_input(tool_name: str, args: dict) -> str:
        from ..tool_runner import ToolRunner
        return ToolRunner.summarize_input(tool_name, args)

    @staticmethod
    def _summarize_output(tool_name: str, raw_output: str) -> str:
        from ..tool_runner import ToolRunner
        return ToolRunner.summarize_output(tool_name, raw_output)
