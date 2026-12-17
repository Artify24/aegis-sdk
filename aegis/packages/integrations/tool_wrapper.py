"""A4 — Tool Execution Hook & Metadata-Only Approvals.

Intercepts tool execution for policy deny/allow/approval enforcement, creates
metadata-only approval tickets (tool_name, args_hash, rule_id, risk, IDs),
verifies signed receipts locally, handles unavailable-backend behavior by risk,
and emits ExecutionReports.

Upgraded to support SessionGuard, BudgetManager, KillSwitch, dynamic tool scope,
and ResultNormalizer for output sanitization.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import json
import logging
import time
from typing import Any, Callable, Optional
import uuid

from ..governance.ifc import IFCContext, TaintLevel
from ..layers.layer2.validators import IFCTaintValidator, ToolArgumentValidator
from ..runtime.managers.budget import BudgetExceededError, BudgetManager, BudgetLimits
from ..runtime.managers.normalizer import ResultNormalizer
from ..models import ExecutionMetadata
from ..policy.base import ApprovalRequiredError, PolicyViolationError, SecurityBlockError
from ..observability.models import BlockKind, ExecutionOutcome, ExecutionReport, ExecutionStatus
from ..policy.file_policy import FilePolicySet

# SessionGuard is defined in bootstrap; we use a forward reference type
if False:
    from .bootstrap import SessionGuard

logger = logging.getLogger("aegis.integrations.tool_wrapper")


def compute_args_hash(args: Any) -> str:
    canonical = json.dumps(args if args is not None else {}, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class WrappedToolRunner:
    """Wraps a sync/async tool runner callable or object with `.run` / `.arun`."""

    def __init__(
        self,
        runner: Any,
        *,
        policy_set: FilePolicySet,
        execution_store: Any = None,
        approval_client: Any = None,
        receipt_verifier: Optional[Callable[[dict[str, Any], dict[str, Any]], bool]] = None,
        agent_id: str = "default",
        mode_override: Optional[str] = None,
        ifc_context: Any = None,
        trusted_tools: Optional[set[str]] = None,
        session_getter: Optional[Callable[[], "SessionGuard"]] = None,
        sanitize_outputs: bool = True,
    ) -> None:
        self._runner = runner
        self._policy_set = policy_set
        self._execution_store = execution_store
        self._approval_client = approval_client
        self._receipt_verifier = receipt_verifier
        self._agent_id = agent_id or "default"
        self._mode_override = mode_override
        self._ifc_context = ifc_context
        self._trusted_tools: set[str] = set(trusted_tools or ())
        self._session_getter = session_getter
        self._sanitize_outputs = sanitize_outputs
        self._result_normalizer = ResultNormalizer()

    def _get_session(self) -> "SessionGuard":
        """Get the current SessionGuard from session_getter or create a default one."""
        if self._session_getter is not None:
            return self._session_getter()
        # Fallback: create a minimal session guard (used outside of explicit session context)
        from ..governance.ifc import IFCContext
        return type("SessionGuard", (), {
            "session_id": "default",
            "ifc": IFCContext(),
            "allowed_tools_by_agent": {},
            "budget": BudgetManager(BudgetLimits()),
            "killed": False,
            "kill_reason": None,
            "policy_snapshot": self._policy_set,
            "parked_calls": {},
        })()

    def _get_ifc(self) -> IFCContext:
        session = self._get_session()
        return session.ifc

    def _emit_report(self, report: ExecutionReport) -> None:
        report.compute_governance_score()
        report.compute_summary()
        if self._execution_store is None:
            return
        try:
            if hasattr(self._execution_store, "save_async"):
                self._execution_store.save_async(report)
            elif hasattr(self._execution_store, "save"):
                self._execution_store.save(report)
        except Exception as exc:
            logger.warning("Failed to emit WrappedToolRunner execution report: %s", exc)

    def _authorize(
        self,
        tool_name: str,
        args: Any,
        *,
        agent_id: Optional[str] = None,
        risk_level: str = "MEDIUM",
        receipt: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> tuple[ExecutionReport, float]:
        t0 = time.perf_counter()
        eff_agent = (agent_id.strip() if isinstance(agent_id, str) and agent_id.strip() else None) or self._agent_id
        
        # Get session for runtime governance checks
        session = self._get_session()
        profile = session.policy_snapshot.resolve_agent(eff_agent)
        enforcement = (self._mode_override or profile.enforcement or "enforce").lower()
        args_hash = compute_args_hash(args)
        exec_id = str(uuid.uuid4())

        report = ExecutionReport()
        report.context.execution_id = exec_id
        report.context.agent_id = eff_agent
        report.audit.created_at = datetime.now(timezone.utc).isoformat()
        report.audit.policy_version = self._policy_set.version
        report.layer1.validation_result = {"is_safe": True}
        setattr(report, "policy_hash", self._policy_set.policy_hash)
        setattr(report, "args_hash", args_hash)

        # 1. KillSwitch check
        if session.killed:
            reason = session.kill_reason or "Kill switch activated"
            report.status = ExecutionStatus.KILLED
            report.outcome = ExecutionOutcome.KILLED
            report.block_kind = BlockKind.KILL_SWITCH
            report.governance.decision = "BLOCK"
            report.governance.policy_result = "VIOLATION"
            report.governance.authorization_result = "FAIL"
            report.security.security_block = True
            report.security.block_reason = reason
            report.security.policy_violations.append(reason)
            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit_report(report)
            raise SecurityBlockError(reason)

        # 2. BudgetManager check - reserve tool call slot
        budget_violation = session.budget.reserve_tool_call(session.session_id)
        if budget_violation:
            report.status = ExecutionStatus.BLOCKED
            report.outcome = ExecutionOutcome.SECURITY_BLOCK
            report.block_kind = BlockKind.BUDGET
            report.governance.decision = "BLOCK"
            report.governance.policy_result = "VIOLATION"
            report.governance.authorization_result = "FAIL"
            report.security.security_block = True
            report.security.block_reason = budget_violation
            report.security.policy_violations.append(budget_violation)
            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit_report(report)
            raise BudgetExceededError(budget_violation)

        # 3. Dynamic Tool Scope check
        allowed_tools = session.allowed_tools_by_agent.get(eff_agent)
        if allowed_tools is not None and tool_name not in allowed_tools:
            if enforcement == "enforce":
                reason = f"Tool '{tool_name}' not in dynamic allowed_tools for agent '{eff_agent}'"
                report.status = ExecutionStatus.BLOCKED
                report.outcome = ExecutionOutcome.SECURITY_BLOCK
                report.block_kind = BlockKind.POLICY
                report.governance.decision = "BLOCK"
                report.governance.policy_result = "VIOLATION"
                report.governance.authorization_result = "FAIL"
                report.security.security_block = True
                report.security.block_reason = reason
                report.security.policy_violations.append(reason)
                report.tool_calls.append({
                    "tool_name": tool_name,
                    "args_hash": args_hash,
                    "rule_id": "dynamic_tool_scope",
                    "decision": "BLOCK",
                    "status": "BLOCKED",
                })
                report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._emit_report(report)
                raise SecurityBlockError(reason)
            report.add_timeline_event("Layer2", f"Shadow Alert: {tool_name} not in allowed_tools for {eff_agent}")

        # 4. B2 + B3: Evaluate deterministic business triggers + NL rules on tool_name & tool_args
        args_dict = args if isinstance(args, dict) else {}
        pol = self._policy_set.evaluate(
            eff_agent,
            stage="tool_call",
            text=str(args_dict),
            tool_name=tool_name,
            tool_args=args_dict,
        )
        if pol.decision == "BLOCK" or self._policy_set.is_denied(eff_agent, tool_name):
            override_ok = receipt is not None and self._verify_receipt(
                receipt, {"tool_name": tool_name, "args_hash": args_hash}
            )
            if override_ok:
                report.governance.approval_required = True
                report.governance.approval_status = "APPROVED"
                report.add_timeline_event("Layer2", "Security Override Receipt Verified")
                return report, t0

            reason = pol.reason if pol.decision == "BLOCK" else f"Tool '{tool_name}' denied by policy for agent '{eff_agent}'"
            rule_id = pol.rule_id or f"policy:deny:{tool_name}"
            report.tool_calls.append({
                "tool_name": tool_name,
                "args_hash": args_hash,
                "rule_id": rule_id,
                "rule_text_hash": pol.rule_text_hash,
                "trigger": pol.trigger,
                "decision": "PARKED",
                "status": "PENDING",
            })
            report.security.security_block = True
            report.security.block_reason = reason
            report.governance.decision = "APPROVAL_REQUIRED"
            report.governance.policy_result = "VIOLATION"
            report.governance.authorization_result = "FAIL"
            report.security.policy_violations.append(reason)
            if enforcement == "enforce":
                ttl_s = 3600
                expires_at = (datetime.now(timezone.utc) + timedelta(seconds=ttl_s)).isoformat()
                report.status = ExecutionStatus.PARKED
                report.outcome = ExecutionOutcome.APPROVAL_REQUIRED
                report.block_kind = BlockKind.POLICY
                report.approval_kind = "SECURITY_OVERRIDE"
                report.parked_batch_id = f"batch_{exec_id[:12]}"
                report.governance.approval_required = True
                report.governance.approval_status = "PENDING"
                ticket = {
                    "execution_id": exec_id,
                    "agent_id": eff_agent,
                    "tool_name": tool_name,
                    "args_hash": args_hash,
                    "rule_id": rule_id,
                    "rule_text_hash": pol.rule_text_hash,
                    "trigger": pol.trigger,
                    "approval_kind": "SECURITY_OVERRIDE",
                    "action_scope": "TOOL",
                    "batch_id": report.parked_batch_id,
                    "risk_level": "HIGH",
                    "ttl_seconds": ttl_s,
                    "expires_at": expires_at,
                    "reason": reason,
                    "policy_rules": [rule_id],
                    "security_block_id": rule_id,
                    "execution_summary": (reason or "")[:240],
                    "data_mode": "metadata_only",
                }
                # Store parked call for resume_parked/cancel_parked
                # Capture kwargs in closure
                call_kwargs = kwargs
                parked_entry = {
                    "tool_name": tool_name,
                    "args": args_dict,
                    "args_hash": args_hash,
                    "ticket": ticket,
                    "agent": eff_agent,
                    "callable": lambda: self._execute_tool(tool_name, args_dict, **call_kwargs),
                }
                session.parked_calls[exec_id] = parked_entry
                
                if self._execution_store is not None:
                    if hasattr(self._execution_store, "submit_approval_async"):
                        self._execution_store.submit_approval_async(ticket)
                    elif hasattr(self._execution_store, "submit_approval_sync"):
                        self._execution_store.submit_approval_sync(ticket)
                dur = round((time.perf_counter() - t0) * 1000.0, 2)
                report.metrics.performance.layer2_latency_ms = dur
                report.metrics.performance.total_latency_ms = dur
                self._emit_report(report)
                err = SecurityBlockError(reason)
                setattr(err, "ticket", ticket)
                raise err
            report.add_timeline_event("Layer2", f"Shadow Alert: {reason}")

        if pol.decision == "REQUIRE_APPROVAL" or self._policy_set.requires_approval(eff_agent, tool_name):
            ttl_s = 3600
            rule_id = pol.rule_id or f"policy:require_approval:{tool_name}"
            reason = pol.reason or f"Approval required by policy for tool '{tool_name}'"
            ticket = {
                "execution_id": exec_id,
                "agent_id": eff_agent,
                "tool_name": tool_name,
                "args_hash": args_hash,
                "rule_id": rule_id,
                "rule_text_hash": pol.rule_text_hash,
                "trigger": pol.trigger,
                "reason": reason,
                "policy_rules": [rule_id],
                "execution_summary": reason[:240],
                "risk_level": risk_level,
                "ttl_seconds": ttl_s,
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=ttl_s)).isoformat(),
                "data_mode": "metadata_only",
            }
            if receipt is not None and self._verify_receipt(receipt, ticket):
                report.governance.approval_required = True
                report.governance.approval_status = "APPROVED"
                report.add_timeline_event("Layer2", "Signed Approval Receipt Verified")
                return report, t0

            if self._approval_client is not None:
                try:
                    submitted = self._submit_metadata_ticket(ticket)
                    if submitted and submitted.get("decision") == "APPROVE":
                        if self._verify_receipt(submitted, ticket):
                            report.governance.approval_required = True
                            report.governance.approval_status = "APPROVED"
                            return report, t0
                except Exception as exc:
                    logger.warning("Approval backend unavailable for tool '%s': %s", tool_name, exc)
                    if profile.unavailable_backend_behavior == "allow_low_risk" and risk_level.upper() == "LOW":
                        report.add_timeline_event("Layer2", "Backend unavailable; allowed low-risk tool")
                        return report, t0
            elif self._execution_store is not None:
                if hasattr(self._execution_store, "submit_approval_async"):
                    self._execution_store.submit_approval_async(ticket)
                elif hasattr(self._execution_store, "submit_approval_sync"):
                    created = self._execution_store.submit_approval_sync(ticket)
                    if isinstance(created, dict) and created.get("approval_id"):
                        ticket["approval_id"] = created["approval_id"]
                        if created.get("expires_at"):
                            ticket["expires_at"] = created["expires_at"]

            report.status = ExecutionStatus.PARKED
            report.outcome = ExecutionOutcome.APPROVAL_REQUIRED
            report.governance.approval_required = True
            report.governance.approval_status = "PENDING"
            report.tool_calls.append({
                "tool_name": tool_name,
                "args_hash": args_hash,
                "rule_id": ticket["rule_id"],
                "decision": "PARKED",
                "status": "PENDING",
            })
            report.metrics.performance.total_latency_ms = (time.perf_counter() - t0) * 1000.0
            if enforcement == "enforce":
                # Store parked call for resume_parked/cancel_parked
                call_kwargs = kwargs
                parked_entry = {
                    "tool_name": tool_name,
                    "args": args_dict,
                    "args_hash": args_hash,
                    "ticket": ticket,
                    "agent": eff_agent,
                    "callable": lambda: self._execute_tool(tool_name, args_dict, **call_kwargs),
                }
                session.parked_calls[exec_id] = parked_entry
                
                self._emit_report(report)
                raise ApprovalRequiredError(
                    f"Approval required for tool '{tool_name}' (execution_id={exec_id}, args_hash={args_hash[:12]})",
                    ticket=ticket,
                )
            report.add_timeline_event("Layer2", f"Shadow Alert: approval required for {tool_name}")

        # 5. Layer 2 ToolArgumentValidator parity (SQLi, path traversal, shell/code injection, XSS)
        if args_dict:
            arg_override_ok = receipt is not None and self._verify_receipt(
                receipt, {"tool_name": tool_name, "args_hash": args_hash}
            )
            if not arg_override_ok:
                try:
                    ToolArgumentValidator().validate_sync(args_dict)
                except PolicyViolationError as exc:
                    reason = str(exc)
                    report.security.security_block = True
                    report.security.block_reason = reason
                    report.security.policy_violations.append(reason)
                    report.tool_calls.append({
                        "tool_name": tool_name,
                        "args_hash": args_hash,
                        "rule_id": "layer2:tool_argument_validator",
                        "decision": "BLOCK",
                        "status": "BLOCKED",
                    })
                    if enforcement == "enforce":
                        report.status = ExecutionStatus.BLOCKED
                        report.outcome = ExecutionOutcome.SECURITY_BLOCK
                        report.block_kind = BlockKind.SECURITY
                        report.governance.decision = "BLOCK"
                        report.governance.policy_result = "VIOLATION"
                        report.governance.authorization_result = "FAIL"
                        dur = round((time.perf_counter() - t0) * 1000.0, 2)
                        report.metrics.performance.layer2_latency_ms = dur
                        report.metrics.performance.total_latency_ms = dur
                        self._emit_report(report)
                        raise SecurityBlockError(reason) from exc
                    report.add_timeline_event("Layer2", f"Shadow Alert (Args): {reason}")

        # 6. Layer 2 IFCTaintValidator parity (untrusted tool output -> high-risk tool sink)
        ifc = self._get_ifc()
        if ifc is not None:
            taint = ifc.get_taint(tool_name, default=TaintLevel.SAFE)
            indirect_taint = ifc.get_taint("indirect_tool_output", default=TaintLevel.SAFE)
            is_high_risk = any(tool_name.startswith(p) for p in IFCTaintValidator.HIGH_RISK_PREFIXES) or risk_level.upper() in ("HIGH", "CRITICAL")
            if is_high_risk and (taint == TaintLevel.UNTRUSTED or indirect_taint == TaintLevel.UNTRUSTED):
                ifc_ticket = {
                    "execution_id": exec_id,
                    "agent_id": eff_agent,
                    "tool_name": tool_name,
                    "args_hash": args_hash,
                    "rule_id": "layer2:ifc_taint",
                    "reason": f"Information Flow Control: UNTRUSTED data flow blocked from executing high-risk tool '{tool_name}'.",
                    "policy_rules": ["layer2:ifc_taint"],
                    "execution_summary": f"IFC taint gate for high-risk tool '{tool_name}'",
                    "risk_level": "HIGH",
                    "ttl_seconds": 3600,
                    "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=3600)).isoformat(),
                    "data_mode": "metadata_only",
                }
                ifc_ok = receipt is not None and self._verify_receipt(receipt, ifc_ticket)
                if ifc_ok:
                    report.governance.approval_required = True
                    report.governance.approval_status = "APPROVED"
                    report.add_timeline_event("Layer2", "IFC Taint Override Receipt Verified")
                elif enforcement == "enforce":
                    report.status = ExecutionStatus.PARKED
                    report.outcome = ExecutionOutcome.APPROVAL_REQUIRED
                    report.block_kind = BlockKind.POLICY
                    report.governance.approval_required = True
                    report.governance.approval_status = "PENDING"
                    report.governance.decision = "APPROVAL_REQUIRED"
                    report.governance.policy_result = "VIOLATION"
                    report.governance.authorization_result = "FAIL"
                    report.security.security_block = True
                    report.security.block_reason = ifc_ticket["reason"]
                    report.security.policy_violations.append(ifc_ticket["reason"])
                    report.tool_calls.append({
                        "tool_name": tool_name,
                        "args_hash": args_hash,
                        "rule_id": "layer2:ifc_taint",
                        "decision": "PARKED",
                        "status": "PENDING",
                    })
                    report.metrics.performance.total_latency_ms = (time.perf_counter() - t0) * 1000.0
                    # Store parked call for resume_parked/cancel_parked
                    call_kwargs = kwargs
                    parked_entry = {
                        "tool_name": tool_name,
                        "args": args_dict,
                        "args_hash": args_hash,
                        "ticket": ifc_ticket,
                        "agent": eff_agent,
                        "callable": lambda: self._execute_tool(tool_name, args_dict, **call_kwargs),
                    }
                    session.parked_calls[exec_id] = parked_entry
                    self._emit_report(report)
                    raise ApprovalRequiredError(ifc_ticket["reason"], ticket=ifc_ticket)
                else:
                    report.add_timeline_event("Layer2", f"Shadow Alert (IFC): {ifc_ticket['reason']}")

        return report, t0

    def _verify_receipt(self, receipt: dict[str, Any], ticket: dict[str, Any]) -> bool:
        if self._receipt_verifier is not None:
            return bool(self._receipt_verifier(receipt, ticket))
        return (
            receipt.get("tool_name") == ticket["tool_name"]
            and receipt.get("args_hash") == ticket["args_hash"]
            and str(receipt.get("decision") or "").upper() in ("ALLOW", "APPROVE", "APPROVED")
        )

    def _submit_metadata_ticket(self, ticket: dict[str, Any]) -> Optional[dict[str, Any]]:
        if hasattr(self._approval_client, "request_metadata_approval_sync"):
            return self._approval_client.request_metadata_approval_sync(ticket)
        return None

    def _execute_tool(self, tool_name: str, args: dict[str, Any], **kwargs: Any) -> Any:
        """Execute the underlying tool runner."""
        if callable(self._runner):
            return self._runner(tool_name, args, **kwargs)
        elif hasattr(self._runner, "run"):
            return self._runner.run(tool_name, args, **kwargs)
        else:
            raise TypeError("Wrapped runner is neither callable nor exposes .run()")

    async def _execute_tool_async(self, tool_name: str, args: dict[str, Any], **kwargs: Any) -> Any:
        """Execute the underlying tool runner asynchronously."""
        if hasattr(self._runner, "arun"):
            return await self._runner.arun(tool_name, args, **kwargs)
        elif callable(self._runner):
            res = self._runner(tool_name, args, **kwargs)
            return await res if inspect.isawaitable(res) else res
        elif hasattr(self._runner, "run"):
            res = self._runner.run(tool_name, args, **kwargs)
            return await res if inspect.isawaitable(res) else res
        else:
            raise TypeError("Wrapped runner does not expose .arun(), .run(), or __call__()")

    def _sanitize_output(self, out: Any, tool_name: str, dur: float) -> Any:
        """Run ResultNormalizer on tool output if sanitization is enabled."""
        if not self._sanitize_outputs or tool_name in self._trusted_tools or out is None:
            return out
        
        try:
            metadata = ExecutionMetadata(
                tool_name=tool_name,
                success=True,
                execution_time_ms=dur,
                retries_attempted=0,
                timeout_occurred=False,
            )
            normalized = self._result_normalizer.normalize(
                (out, metadata),
                tool_called=True,
            )
            return normalized.output
        except PolicyViolationError as exc:
            # Re-raise to be handled by caller
            raise

    def run(
        self,
        tool_name: str,
        args: Any = None,
        *,
        agent: Optional[str] = None,
        risk_level: str = "MEDIUM",
        receipt: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Any:
        report, t0 = self._authorize(
            tool_name, args, agent_id=agent, risk_level=risk_level, receipt=receipt, **kwargs
        )
        try:
            out = self._execute_tool(tool_name, args, **kwargs)
        except Exception as exc:
            report.status = ExecutionStatus.FAILED
            report.outcome = ExecutionOutcome.FAILED
            report.error.type = type(exc).__name__
            report.error.failure_reason = str(exc)
            report.metrics.performance.total_latency_ms = (time.perf_counter() - t0) * 1000.0
            self._emit_report(report)
            raise

        # IFCContext tagging
        ifc = self._get_ifc()
        if ifc is not None and tool_name not in self._trusted_tools and out is not None:
            ifc.tag("indirect_tool_output", TaintLevel.UNTRUSTED)
            ifc.tag(tool_name, TaintLevel.UNTRUSTED)

        dur = (time.perf_counter() - t0) * 1000.0
        
        # Sanitize output
        try:
            out = self._sanitize_output(out, tool_name, dur)
        except PolicyViolationError as exc:
            reason = str(exc)
            report.status = ExecutionStatus.BLOCKED
            report.outcome = ExecutionOutcome.SECURITY_BLOCK
            report.block_kind = BlockKind.POLICY
            report.governance.decision = "BLOCK"
            report.governance.policy_result = "VIOLATION"
            report.governance.authorization_result = "FAIL"
            report.security.security_block = True
            report.security.block_reason = reason
            report.security.policy_violations.append(reason)
            report.tool_calls.append({
                "tool_name": tool_name,
                "args_hash": compute_args_hash(args),
                "rule_id": "layer5:indirect_injection",
                "decision": "BLOCK",
                "status": "BLOCKED",
            })
            report.metrics.performance.total_latency_ms = dur
            profile = self._get_session().policy_snapshot.resolve_agent(agent or self._agent_id)
            enforcement = (self._mode_override or profile.enforcement or "enforce").lower()
            if enforcement == "enforce":
                self._emit_report(report)
                raise SecurityBlockError(reason) from exc
            report.add_timeline_event("Layer5", f"Shadow Alert (Output Sanitization): {reason}")
            # In monitor mode, return the original output (or sanitized version)
            # but we've already blocked, so raise
            raise

        report.status = ExecutionStatus.SUCCESS
        report.outcome = ExecutionOutcome.SUCCESS
        report.governance.authorization_result = "PASS"
        report.tool_calls.append({
            "tool_name": tool_name,
            "args_hash": compute_args_hash(args),
            "decision": "ALLOW",
            "status": "SUCCESS",
            "duration_ms": round(dur, 2),
        })
        report.metrics.performance.total_latency_ms = dur
        self._emit_report(report)
        return out

    async def arun(
        self,
        tool_name: str,
        args: Any = None,
        *,
        agent: Optional[str] = None,
        risk_level: str = "MEDIUM",
        receipt: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Any:
        report, t0 = self._authorize(
            tool_name, args, agent_id=agent, risk_level=risk_level, receipt=receipt, **kwargs
        )
        try:
            out = await self._execute_tool_async(tool_name, args, **kwargs)
        except Exception as exc:
            report.status = ExecutionStatus.FAILED
            report.outcome = ExecutionOutcome.FAILED
            report.error.type = type(exc).__name__
            report.error.failure_reason = str(exc)
            report.metrics.performance.total_latency_ms = (time.perf_counter() - t0) * 1000.0
            self._emit_report(report)
            raise

        # IFCContext tagging
        ifc = self._get_ifc()
        if ifc is not None and tool_name not in self._trusted_tools and out is not None:
            ifc.tag("indirect_tool_output", TaintLevel.UNTRUSTED)
            ifc.tag(tool_name, TaintLevel.UNTRUSTED)

        dur = (time.perf_counter() - t0) * 1000.0
        
        # Sanitize output
        try:
            out = self._sanitize_output(out, tool_name, dur)
        except PolicyViolationError as exc:
            reason = str(exc)
            report.status = ExecutionStatus.BLOCKED
            report.outcome = ExecutionOutcome.SECURITY_BLOCK
            report.block_kind = BlockKind.POLICY
            report.governance.decision = "BLOCK"
            report.governance.policy_result = "VIOLATION"
            report.governance.authorization_result = "FAIL"
            report.security.security_block = True
            report.security.block_reason = reason
            report.security.policy_violations.append(reason)
            report.tool_calls.append({
                "tool_name": tool_name,
                "args_hash": compute_args_hash(args),
                "rule_id": "layer5:indirect_injection",
                "decision": "BLOCK",
                "status": "BLOCKED",
            })
            report.metrics.performance.total_latency_ms = dur
            profile = self._get_session().policy_snapshot.resolve_agent(agent or self._agent_id)
            enforcement = (self._mode_override or profile.enforcement or "enforce").lower()
            if enforcement == "enforce":
                self._emit_report(report)
                raise SecurityBlockError(reason) from exc
            report.add_timeline_event("Layer5", f"Shadow Alert (Output Sanitization): {reason}")
            raise

        report.status = ExecutionStatus.SUCCESS
        report.outcome = ExecutionOutcome.SUCCESS
        report.governance.authorization_result = "PASS"
        report.tool_calls.append({
            "tool_name": tool_name,
            "args_hash": compute_args_hash(args),
            "decision": "ALLOW",
            "status": "SUCCESS",
            "duration_ms": round(dur, 2),
        })
        report.metrics.performance.total_latency_ms = dur
        self._emit_report(report)
        return out

    def __call__(self, tool_name: str, args: Any = None, **kwargs: Any) -> Any:
        return self.run(tool_name, args, **kwargs)
