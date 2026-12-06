from __future__ import annotations
from typing import Sequence, Any, Optional
import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
import secrets

from langchain_core.tools import BaseTool
from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from ..kernel.state import State

from ...hitl.binding import ApprovalGrant, ApprovalTicketRequest
from ...models import ProposedAction, GovernanceResult, ExecutionMetadata, NormalizedExecutionResult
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
from ..events.models import ToolStarted, ToolFinished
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
        hitl_timeout_seconds: float = 300.0,
        hitl_poll_interval_seconds: float = 1.0,
        approval_client: Any = None,
    ):
        self.event_bus = event_bus
        self.hook_manager = hook_manager
        self.hitl_mode = str(hitl_mode or "chat").strip().lower()
        self.hitl_timeout_seconds = float(hitl_timeout_seconds)
        self.hitl_poll_interval_seconds = float(hitl_poll_interval_seconds)
        self.approval_client = approval_client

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
        self.normalizer = ResultNormalizer()
        
        self.default_timeout = timeout_seconds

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

        state_dict = dict(state) if isinstance(state, dict) else (state.model_dump() if hasattr(state, "model_dump") else dict(state))
        aegis_mode = str(state_dict.get("aegis_mode") or layer1_dict.get("aegis_mode", "enforce") or "enforce").strip().lower()
        is_monitor = aegis_mode in ("monitor", "monitoring")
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

        exec_ctx = ExecutionContext(
            request=AgentRequest(
                prompt="",
                metadata={"allowed_tools": layer1_ctx.allowed_tools, "aegis_mode": aegis_mode}
            ),
            layer1=layer1_ctx,
            state=state_dict,
            metadata={"aegis_mode": aegis_mode},
        )

        results = []
        telemetry_entries = []
        global_execution_id = str(state_dict.get("execution_id") or uuid.uuid4())
        session_id = ((config or {}).get("configurable") or {}).get("thread_id") or global_execution_id
        exec_ctx.execution_id = global_execution_id
        policy_rules = list(state_dict.get("policy_rules") or [])
        deferred_reasons = list(layer1_dict.get("deferred_dashboard_approvals") or [])
        step_batch_id = f"batch_{uuid.uuid4().hex[:16]}"
        _READ_ONLY_INTENTS = {"EMAIL_READ", "DATABASE_READ", "FILE_READ", "WEB_SEARCH"}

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
            if tool_name not in allowed:
                reason = f"Tool-scope violation: Tool '{tool_name}' is not in authorized list {allowed}"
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

            gov_result: GovernanceResult = await self.governance_engine.evaluate(action, exec_ctx)
            if not gov_result.approved and not gov_result.requires_approval:
                if is_monitor:
                    monitoring_alerts.append({
                        "layer": "layer2_governance",
                        "type": gov_result.failed_validator or "GovernanceViolation",
                        "reason": gov_result.failure_reason or "Governance check flagged violation",
                    })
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

            needs_approval = bool(gov_result.requires_approval)
            approval_reason = gov_result.approval_reason or ""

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
                    if not approval_reason:
                        approval_reason = str(appr_exc)
                except PolicyViolationError:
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

            risk_upper = str(layer1_ctx.risk_level or "LOW").upper()
            intent_now = str(layer1_ctx.intent or "")
            is_high_risk = (
                (risk_upper in ("HIGH", "CRITICAL") or layer1_ctx.execution_recommendation == "require_human_approval")
                and intent_now not in _READ_ONLY_INTENTS
            )
            if not needs_approval and self.hitl_mode in ("dashboard", "off") and (is_high_risk or deferred_reasons):
                needs_approval = True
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
                    pending_tickets.append(
                        ApprovalTicketRequest(
                            execution_id=global_execution_id,
                            session_id=session_id,
                            tool_call_id=tool_call_id,
                            tool_name=tool_name,
                            args=tool_args if isinstance(tool_args, dict) else {},
                            client_nonce=nonce,
                            risk_level=risk_upper if risk_upper in ("LOW", "MEDIUM", "HIGH", "CRITICAL") else "HIGH",
                            risk_score=float(layer1_ctx.risk_score or 0.8),
                            reason=approval_reason or f"Dashboard approval required for '{tool_name}'.",
                            policy_rules=policy_rules,
                            ttl_seconds=min(900, max(1, int(self.hitl_timeout_seconds or 300))),
                            batch_id=step_batch_id,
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

        # Phase B — Out-of-band batch approval wait BEFORE running ANY tool in staged_calls.
        grants_by_tc_id: dict[str, ApprovalGrant] = {}
        if pending_tickets and staged_calls:
            if self.approval_client is None:
                raise ApprovalUnavailableError(
                    "hitl_mode='dashboard' requires an active ApprovalClient (check backend_url and api_key)."
                )
            grants_by_tc_id = await self.approval_client.request_and_wait_batch(
                pending_tickets,
                total_timeout_seconds=self.hitl_timeout_seconds,
                poll_interval_seconds=self.hitl_poll_interval_seconds,
            )

        # Phase C — Execute verified/approved tool calls cleanly with per-call grant checks.
        for item in staged_calls:
            tool_call = item["tool_call"]
            action = item["action"]
            tool_name = tool_call["name"]
            tool_args = tool_call["args"]
            tool_call_id = tool_call["id"]

            if self.budget_manager is not None:
                budget_violation = self.budget_manager.reserve_tool_call(session_id)
                if budget_violation:
                    reason = f"Budget exceeded: {budget_violation}"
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
                    break

            grant = grants_by_tc_id.get(tool_call_id)
            prev_hitl_id = exec_ctx.layer1.hitl_approved_action_id
            prev_hitl_hash = exec_ctx.layer1.hitl_approved_args_hash
            prev_is_approved = exec_ctx.layer1.is_approved

            try:
                if grant is not None:
                    grant.verify_against(
                        tool_name,
                        tool_args if isinstance(tool_args, dict) else {},
                        execution_id=global_execution_id,
                        tool_call_id=tool_call_id,
                        expected_nonce=pending_nonces[tool_call_id],
                    )
                    exec_ctx.layer1.hitl_approved_action_id = grant.approval_id
                    exec_ctx.layer1.hitl_approved_args_hash = grant.args_hash
                    exec_ctx.layer1.is_approved = True
                    exec_ctx.metadata["active_approval_grant"] = grant

                    recheck = await self.governance_engine.evaluate(action, exec_ctx)
                    if not recheck.approved:
                        raise PolicyViolationError(
                            recheck.failure_reason or f"Governance re-check denied '{tool_name}' after approval."
                        )

                    if self.hook_manager:
                        await self.hook_manager.before_tool({
                            "name": tool_name,
                            "args": tool_args,
                            "id": tool_call_id,
                            "is_approved": True,
                            "approval_grant": grant,
                            "hitl_mode": self.hitl_mode,
                            "aegis_mode": aegis_mode,
                            "monitoring_alerts": monitoring_alerts,
                        })

                if self.event_bus:
                    await self.event_bus.publish(ToolStarted(tool_name=tool_name, arguments=tool_args))

                # 3. Layer 3 Runtime Execution
                try:
                    registered_tool = self.registry.get_tool(tool_name)
                    retry_policy = registered_tool.metadata.retry_policy
                    timeout = registered_tool.metadata.timeout_seconds
                except Exception as e:
                    error_content = f"Error: Tool {tool_name} not found in Registry."
                    results.append(ToolMessage(content=error_content, name=tool_name, tool_call_id=tool_call_id))
                    telemetry_entries.append({
                        "tool_call_id": tool_call_id,
                        "tool": tool_name,
                        "category": self._infer_category(tool_name),
                        "status": "FAILED",
                        "started_at": datetime.now(timezone.utc).isoformat(),
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "duration_ms": 0.0,
                        "retry_count": 0,
                        "input_summary": self._summarize_input(tool_name, tool_args),
                        "output_summary": error_content,
                        "error": str(e),
                    })
                    continue

                started_at = datetime.now(timezone.utc).isoformat()
                start_time = time.time()

                async def timed_execution(action):
                    return await self.timeout_manager.execute_with_timeout(
                        self.executor.execute,
                        timeout_seconds=timeout,
                        fallback_name=tool_name,
                        action=action,
                    )

                result, metadata = await self.retry_manager.execute_with_retry(
                    timed_execution,
                    retry_policy=retry_policy,
                    action=action,
                )

                if self.hook_manager:
                    try:
                        await self.hook_manager.after_tool({
                            "tool": tool_name,
                            "arguments": tool_args,
                            "result": result,
                            "success": bool(getattr(metadata, "success", True)),
                        })
                    except Exception:
                        logger.warning("after_tool hook error for %s", tool_name, exc_info=True)

                end_time = time.time()
                finished_at = datetime.now(timezone.utc).isoformat()
                duration_ms = (end_time - start_time) * 1000

                metadata.action_id = tool_call_id
                metadata.execution_id = global_execution_id
                metadata.start_time = start_time
                metadata.end_time = end_time
                metadata.status = "completed" if metadata.success else "failed"

                try:
                    normalized: NormalizedExecutionResult = self.normalizer.normalize((result, metadata))
                except PolicyViolationError as norm_err:
                    if not is_monitor:
                        raise
                    monitoring_alerts.append({
                        "layer": "layer2_normalizer",
                        "type": "PolicyViolationError",
                        "reason": str(norm_err),
                    })
                    normalized = NormalizedExecutionResult(
                        tool_name=tool_name,
                        success=metadata.success,
                        output=str(result),
                        truncated=False,
                        execution_metadata=metadata,
                    )

                _UNTRUSTED_READ_PREFIXES = (
                    "search_", "web_", "browser_", "fetch_", "scrape_",
                    "email_read", "read_email", "inbox_", "file_read", "read_file",
                )
                if any(tool_name.lower().startswith(p) for p in _UNTRUSTED_READ_PREFIXES):
                    ifc.tag("indirect_tool_output", TaintLevel.UNTRUSTED)
                    ifc.tag(f"tool_output:{tool_name}", TaintLevel.UNTRUSTED)

                if self.event_bus:
                    await self.event_bus.publish(ToolFinished(
                        tool_name=tool_name,
                        success=metadata.success,
                        result=normalized.output,
                        execution_time_ms=metadata.execution_time_ms,
                    ))

                telemetry_entries.append({
                    "tool_call_id": tool_call_id,
                    "tool": tool_name,
                    "category": self._infer_category(tool_name),
                    "status": "SUCCESS" if metadata.success else "FAILED",
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "duration_ms": round(duration_ms, 2),
                    "retry_count": metadata.retries_attempted,
                    "input_summary": self._summarize_input(tool_name, tool_args),
                    "output_summary": self._summarize_output(tool_name, normalized.output),
                    "error": metadata.exception_details if not metadata.success else None,
                    "approval_id": grant.approval_id if grant else None,
                    "approval_status": "APPROVED" if grant else "NONE",
                    "approved_by": grant.decided_by if grant else None,
                    "approved_at": grant.decided_at if grant else None,
                    "receipt_signature": grant.receipt_signature if grant else None,
                })

                results.append(ToolMessage(content=normalized.output, name=tool_name, tool_call_id=tool_call_id))
            finally:
                exec_ctx.layer1.hitl_approved_action_id = prev_hitl_id
                exec_ctx.layer1.hitl_approved_args_hash = prev_hitl_hash
                exec_ctx.layer1.is_approved = prev_is_approved
                exec_ctx.metadata.pop("active_approval_grant", None)
            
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
        """Infer tool category from its name prefix."""
        prefixes = {
            "github_": "github",
            "db_": "database",
            "email_": "email",
            "browser_": "browser",
            "file_": "filesystem",
            "search_": "search",
        }
        for prefix, category in prefixes.items():
            if tool_name.startswith(prefix):
                return category
        return "general"

    @staticmethod
    def _summarize_input(tool_name: str, args: dict) -> str:
        """Generate a concise human-readable input summary. Never expose secrets."""
        try:
            parts = []
            for key, val in list(args.items())[:4]:
                key_lower = key.lower()
                if any(s in key_lower for s in ("password", "token", "secret", "key", "api")):
                    continue
                val_str = str(val)
                if len(val_str) > 80:
                    val_str = val_str[:77] + "..."
                parts.append(f"{key}={val_str}")
            return ", ".join(parts) if parts else "(no args)"
        except Exception:
            return "(unable to summarize)"

    @staticmethod
    def _summarize_output(tool_name: str, raw_output: str) -> str:
        """Generate a concise human-readable output summary from raw JSON."""
        import json as _json
        try:
            data = _json.loads(raw_output)
            status = data.get("status", "")

            # Database tools
            if tool_name.startswith("db_"):
                if "data" in data and isinstance(data["data"], list):
                    count = len(data["data"])
                    return f"Retrieved {count} row{'s' if count != 1 else ''} from database"
                if "rows_affected" in data:
                    return f"{data['rows_affected']} row(s) affected"
                if "message" in data:
                    return data["message"]
                return f"Database operation {status}"

            # GitHub tools
            if tool_name.startswith("github_"):
                if "issues" in data and isinstance(data["issues"], list):
                    return f"Retrieved {len(data['issues'])} GitHub issues"
                if "repositories" in data and isinstance(data["repositories"], list):
                    return f"Retrieved {len(data['repositories'])} repositories"
                if "message" in data:
                    return data["message"]
                return f"GitHub operation {status}"

            # Email tools
            if tool_name.startswith("email_"):
                if "message" in data:
                    return data["message"]
                return f"Email operation {status}"

            # Generic fallback
            if "message" in data:
                msg = data["message"]
                return msg[:200] if len(msg) > 200 else msg
            return f"Operation completed ({status})" if status else raw_output[:150]

        except (_json.JSONDecodeError, AttributeError):
            # Not JSON â€” return truncated text
            return raw_output[:150] if raw_output else "(empty response)"
