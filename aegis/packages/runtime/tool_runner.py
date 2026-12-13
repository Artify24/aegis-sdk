"""Shared governed single-tool execution runner for ExecutorNode & ResumeWorker."""

from __future__ import annotations

from datetime import datetime, timezone
import json as _json
import logging
import time
from typing import Any, Optional

from langchain_core.messages import ToolMessage

from ..governance.ifc import TaintLevel
from ..hitl.binding import ApprovalGrant
from ..models import NormalizedExecutionResult, ProposedAction
from ..policy.base import PolicyViolationError
from .events.models import KillSwitchActivated, ToolFinished, ToolStarted

logger = logging.getLogger(__name__)

_UNTRUSTED_READ_PREFIXES = (
    "search_",
    "web_",
    "browser_",
    "fetch_",
    "scrape_",
    "email_read",
    "read_email",
    "inbox_",
    "file_read",
    "read_file",
)


class ToolRunner:
    """Executes one validated/approved tool call with uniform governance, retry, timeout, and telemetry."""

    def __init__(
        self,
        *,
        registry: Any,
        executor: Any,
        retry_manager: Any,
        timeout_manager: Any,
        normalizer: Any,
        governance_engine: Any,
        hook_manager: Any = None,
        event_bus: Any = None,
        budget_manager: Any = None,
        approval_public_keys: Optional[dict[str, str]] = None,
        hitl_mode: str = "chat",
    ) -> None:
        self.registry = registry
        self.executor = executor
        self.retry_manager = retry_manager
        self.timeout_manager = timeout_manager
        self.normalizer = normalizer
        self.governance_engine = governance_engine
        self.hook_manager = hook_manager
        self.event_bus = event_bus
        self.budget_manager = budget_manager
        self.approval_public_keys = dict(approval_public_keys) if approval_public_keys is not None else None
        self.hitl_mode = str(hitl_mode or "chat").strip().lower()

    async def execute_one(
        self,
        *,
        tool_call: dict[str, Any],
        action: ProposedAction,
        exec_ctx: Any,
        layer1_ctx: Any,
        ifc: Any,
        global_execution_id: str,
        session_id: str,
        aegis_mode: str,
        is_monitor: bool,
        monitoring_alerts: list[dict[str, Any]],
        grant: Optional[ApprovalGrant] = None,
        expected_nonce: Optional[str] = None,
        run_before_hook_when_unapproved: bool = False,
    ) -> tuple[ToolMessage, dict[str, Any], bool]:
        """Run one tool call cleanly and return ``(tool_message, telemetry_entry, abort_batch)``."""
        tool_name = str(tool_call.get("name") or action.tool_name)
        tool_args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else action.arguments
        tool_call_id = str(tool_call.get("id") or "")

        if self.budget_manager is not None:
            budget_violation = self.budget_manager.reserve_tool_call(session_id)
            if budget_violation:
                reason = f"Budget exceeded: {budget_violation}"
                logger.critical("[ToolRunner] %s", reason)
                if self.event_bus:
                    await self.event_bus.publish(
                        KillSwitchActivated(
                            source="Budget",
                            reason=reason,
                            metadata={"session_id": session_id},
                        )
                    )
                layer1_ctx.session_killed = True
                exec_ctx.state["session_killed"] = True
                msg = ToolMessage(
                    content=f"Execution blocked: {reason}",
                    name=tool_name,
                    tool_call_id=tool_call_id,
                )
                entry = {
                    "tool_call_id": tool_call_id,
                    "tool": tool_name,
                    "category": self.infer_category(tool_name),
                    "status": "KILLED",
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "duration_ms": 0.0,
                    "retry_count": 0,
                    "input_summary": self.summarize_input(tool_name, tool_args),
                    "output_summary": reason,
                    "error": reason,
                }
                return msg, entry, True

        prev_hitl_id = exec_ctx.layer1.hitl_approved_action_id
        prev_hitl_hash = exec_ctx.layer1.hitl_approved_args_hash
        prev_is_approved = exec_ctx.layer1.is_approved

        try:
            if grant is not None:
                nonce = expected_nonce if expected_nonce is not None else grant.client_nonce
                grant.verify_against(
                    tool_name,
                    tool_args if isinstance(tool_args, dict) else {},
                    execution_id=global_execution_id,
                    tool_call_id=tool_call_id,
                    expected_nonce=nonce,
                    expected_session_id=session_id,
                    public_keys=self.approval_public_keys,
                    expected_approval_kind=grant.approval_kind,
                    expected_action_scope=grant.action_scope,
                    expected_prompt_hash=grant.prompt_hash,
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
            elif run_before_hook_when_unapproved:
                # Re-validate unapproved sibling calls during deferred ResumeWorker wakeup.
                recheck = await self.governance_engine.evaluate(action, exec_ctx)
                if not recheck.approved:
                    raise PolicyViolationError(
                        recheck.failure_reason or f"Governance denied '{tool_name}' during resume."
                    )
                if self.hook_manager:
                    await self.hook_manager.before_tool({
                        "name": tool_name,
                        "args": tool_args,
                        "id": tool_call_id,
                        "is_approved": False,
                        "hitl_mode": self.hitl_mode,
                        "aegis_mode": aegis_mode,
                        "monitoring_alerts": monitoring_alerts,
                    })

            if self.event_bus:
                await self.event_bus.publish(ToolStarted(tool_name=tool_name, arguments=tool_args))

            try:
                registered_tool = self.registry.get_tool(tool_name)
                retry_policy = registered_tool.metadata.retry_policy
                timeout = registered_tool.metadata.timeout_seconds
            except Exception as exc:
                error_content = f"Error: Tool {tool_name} not found in Registry."
                now_iso = datetime.now(timezone.utc).isoformat()
                return (
                    ToolMessage(content=error_content, name=tool_name, tool_call_id=tool_call_id),
                    {
                        "tool_call_id": tool_call_id,
                        "tool": tool_name,
                        "category": self.infer_category(tool_name),
                        "status": "FAILED",
                        "started_at": now_iso,
                        "finished_at": now_iso,
                        "duration_ms": 0.0,
                        "retry_count": 0,
                        "input_summary": self.summarize_input(tool_name, tool_args),
                        "output_summary": error_content,
                        "error": str(exc),
                    },
                    False,
                )

            started_at = datetime.now(timezone.utc).isoformat()
            start_time = time.time()

            async def timed_execution(action: ProposedAction) -> Any:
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

            bypass_output_scan = bool(
                grant is not None
                and str(getattr(grant, "approval_kind", "") or "").upper() in {"POLICY_OVERRIDE", "SECURITY_OVERRIDE"}
                and grant.tool_name == tool_name
            )
            # Get risk level from context for lazy Layer 5
            risk_level = (
                getattr(layer1_ctx, "risk_level", None)
                or (getattr(exec_ctx, "layer1", None) and getattr(exec_ctx.layer1, "risk_level", None))
                or "LOW"
            )
            
            try:
                normalized: NormalizedExecutionResult = self.normalizer.normalize(
                    (result, metadata),
                    bypass_model_scan=bypass_output_scan,
                    risk_level=risk_level,
                    tool_called=True,  # We're in tool runner, so a tool was called
                )
            except PolicyViolationError as norm_err:
                if not is_monitor:
                    norm_err.tool_name = getattr(norm_err, "tool_name", None) or tool_name
                    norm_err.arguments = getattr(norm_err, "arguments", None) or (
                        tool_args if isinstance(tool_args, dict) else {}
                    )
                    norm_err.tool_call_id = getattr(norm_err, "tool_call_id", None) or tool_call_id
                    if not getattr(norm_err, "policy_id", None):
                        norm_err.policy_id = "pol_indirect_injection"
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
                    metadata=metadata,
                )

            if any(tool_name.lower().startswith(p) for p in _UNTRUSTED_READ_PREFIXES):
                ifc.tag("indirect_tool_output", TaintLevel.UNTRUSTED)
                ifc.tag(f"tool_output:{tool_name}", TaintLevel.UNTRUSTED)

            if self.event_bus:
                await self.event_bus.publish(
                    ToolFinished(
                        tool_name=tool_name,
                        success=metadata.success,
                        result=normalized.output,
                        execution_time_ms=metadata.execution_time_ms,
                    )
                )

            entry = {
                "tool_call_id": tool_call_id,
                "tool": tool_name,
                "category": self.infer_category(tool_name),
                "status": "SUCCESS" if metadata.success else "FAILED",
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_ms": round(duration_ms, 2),
                "retry_count": metadata.retries_attempted,
                "input_summary": self.summarize_input(tool_name, tool_args),
                "output_summary": self.summarize_output(tool_name, normalized.output),
                "error": metadata.exception_details if not metadata.success else None,
                "approval_id": grant.approval_id if grant else None,
                "approval_status": "APPROVED" if grant else "NONE",
                "approval_kind": grant.approval_kind if grant else None,
                "approved_by": grant.decided_by if grant else None,
                "approved_by_role": grant.decided_by_role if grant else None,
                "approved_at": grant.decided_at if grant else None,
                "receipt_key_id": grant.key_id if grant else None,
                "receipt_algorithm": grant.signature_algorithm if grant else None,
                "receipt_signature": grant.receipt_signature if grant else None,
            }
            return ToolMessage(content=normalized.output, name=tool_name, tool_call_id=tool_call_id), entry, False
        finally:
            exec_ctx.layer1.hitl_approved_action_id = prev_hitl_id
            exec_ctx.layer1.hitl_approved_args_hash = prev_hitl_hash
            exec_ctx.layer1.is_approved = prev_is_approved
            exec_ctx.metadata.pop("active_approval_grant", None)

    @staticmethod
    def infer_category(tool_name: str) -> str:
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
    def summarize_input(tool_name: str, args: dict[str, Any]) -> str:
        try:
            parts = []
            for key, val in list((args or {}).items())[:4]:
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
    def summarize_output(tool_name: str, raw_output: str) -> str:
        try:
            data = _json.loads(raw_output)
            status = data.get("status", "")
            if tool_name.startswith("db_"):
                if "data" in data and isinstance(data["data"], list):
                    count = len(data["data"])
                    return f"Retrieved {count} row{'s' if count != 1 else ''} from database"
                if "rows_affected" in data:
                    return f"{data['rows_affected']} row(s) affected"
                if "message" in data:
                    return data["message"]
                return f"Database operation {status}"
            if tool_name.startswith("github_"):
                if "issues" in data and isinstance(data["issues"], list):
                    return f"Retrieved {len(data['issues'])} GitHub issues"
                if "repositories" in data and isinstance(data["repositories"], list):
                    return f"Retrieved {len(data['repositories'])} repositories"
                if "message" in data:
                    return data["message"]
                return f"GitHub operation {status}"
            if tool_name.startswith("email_"):
                if "message" in data:
                    return data["message"]
                return f"Email operation {status}"
            if "message" in data:
                msg = str(data["message"])
                return msg[:200] if len(msg) > 200 else msg
            return f"Operation completed ({status})" if status else str(raw_output)[:150]
        except (_json.JSONDecodeError, AttributeError, TypeError):
            return str(raw_output)[:150] if raw_output else "(empty response)"
