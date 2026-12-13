"""Non-blocking parked execution exception and background ResumeWorker."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from typing import Any, Awaitable, Callable, Optional
import uuid

from ..hitl.binding import ApprovalGrant, ApprovalTicketRequest
from ..hitl.parked import ParkedBatch, ParkedLedger
from ..models import ApprovalKind, ExecutionOutcome, ParkedState
from ..observability.models import ExecutionStatus
from ..policy.base import ApprovalIntegrityError, ApprovalUnavailableError
from .transcript import SessionTranscript

logger = logging.getLogger(__name__)


class ExecutionParked(Exception):
    """Raised internally inside Kernel.run() when an execution parks cleanly."""

    def __init__(self, batch: ParkedBatch) -> None:
        self.batch = batch
        self.execution_id = batch.execution_id
        self.batch_id = batch.batch_id
        self.block_kind = batch.block_kind
        self.reason = batch.park_reason
        self.approvals = [
            {
                "approval_id": action.approval_id,
                "tool_call_id": action.tool_call_id,
                "tool_name": action.tool_name,
                "approval_kind": action.approval_kind,
                "action_scope": action.action_scope,
                "policy_id": action.policy_id,
                "security_block_id": action.security_block_id,
                "status": action.state,
            }
            for action in batch.actions
        ]
        super().__init__(f"Execution parked ({batch.block_kind}): {batch.park_reason}")


async def submit_parked_tickets(
    approval_client: Any,
    tickets: list[ApprovalTicketRequest],
) -> list[dict[str, Any]]:
    """Create approval tickets without blocking/polling for human decisions."""
    if not tickets:
        return []
    if approval_client is None:
        raise ApprovalUnavailableError(
            "hitl_mode='dashboard' requires an active ApprovalClient to create parked approvals."
        )
    if hasattr(approval_client, "create_batch"):
        records = await approval_client.create_batch(tickets)
        if isinstance(records, dict):
            return list(records.get("approvals") or [])
        return list(records or [])
    if hasattr(approval_client, "create_approval"):
        return [await approval_client.create_approval(t) for t in tickets]
    if hasattr(approval_client, "request_approval"):
        return [await approval_client.request_approval(t) for t in tickets]
    raise ApprovalUnavailableError(
        "Configured ApprovalClient does not expose create_batch or create_approval."
    )


def _parse_iso_utc(raw: str) -> Optional[datetime]:
    val = str(raw or "").strip()
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


class ResumeWorker:
    """In-process background worker polling decisions and resuming parked runs."""

    def __init__(
        self,
        *,
        ledger: ParkedLedger,
        approval_client: Any = None,
        approval_public_keys: Optional[dict[str, str]] = None,
        execution_store: Any = None,
        session_transcript: Optional[SessionTranscript] = None,
        poll_interval_seconds: float = 2.0,
        max_concurrent_resumes: int = 8,
        lease_ttl_seconds: int = 60,
        worker_id: Optional[str] = None,
        security_override_enabled: bool = True,
        resume_handler: Optional[
            Callable[[ParkedBatch, dict[str, ApprovalGrant]], Awaitable[dict[str, Any]]]
        ] = None,
        on_terminal: Optional[Callable[[ParkedBatch, ExecutionOutcome, str], Awaitable[None]]] = None,
    ) -> None:
        self.ledger = ledger
        self.approval_client = approval_client
        self.approval_public_keys = dict(approval_public_keys or {}) or None
        self.execution_store = execution_store
        self.session_transcript = session_transcript
        self.poll_interval_seconds = max(0.05, float(poll_interval_seconds))
        self.max_concurrent_resumes = max(1, int(max_concurrent_resumes))
        self.lease_ttl_seconds = max(5, int(lease_ttl_seconds))
        self._worker_id = worker_id or f"resume-worker-{uuid.uuid4().hex[:10]}"
        self.security_override_enabled = bool(security_override_enabled)
        self.resume_handler = resume_handler
        self.on_terminal = on_terminal

        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._tick_lock = asyncio.Lock()

    def start(self) -> None:
        """Start the background polling loop if an event loop is running."""
        if self._task is not None and not self._task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._stop_event = asyncio.Event()
        self._task = loop.create_task(self._run_loop(), name="aegis-resume-worker")

    async def stop(self) -> None:
        """Cancel and await the background polling loop cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.debug("ResumeWorker task raised during shutdown", exc_info=True)

    async def _run_loop(self) -> None:
        while self._stop_event is not None and not self._stop_event.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("ResumeWorker tick error", exc_info=True)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_seconds)
            except asyncio.TimeoutError:
                continue

    def _log_batch(self, level: int, msg: str, batch: ParkedBatch, *, approval_id: str = "", state: Optional[str] = None) -> None:
        eff_approval_id = approval_id or (batch.actions[0].approval_id if batch.actions else "")
        logger.log(
            level,
            "%s workspace_id=%s project_id=%s session_id=%s execution_id=%s batch_id=%s approval_id=%s state=%s",
            msg,
            getattr(batch, "workspace_id", "") or "-",
            getattr(batch, "project_id", "") or "-",
            batch.session_id or "-",
            batch.execution_id,
            batch.batch_id,
            eff_approval_id or "-",
            state or batch.state,
        )

    async def tick(self) -> int:
        """Poll all non-terminal parked batches concurrently (bounded) and drive transitions."""
        async with self._tick_lock:
            active = (
                self.ledger.list_due()
                if hasattr(self.ledger, "list_due")
                else self.ledger.list_active()
            )
            if not active:
                return 0
            sem = asyncio.Semaphore(self.max_concurrent_resumes)

            async def _run_one(b: ParkedBatch) -> bool:
                async with sem:
                    return await self._process_batch(b)

            outcomes = await asyncio.gather(
                *(_run_one(batch) for batch in active),
                return_exceptions=True,
            )
            processed = 0
            for res in outcomes:
                if isinstance(res, Exception):
                    logger.warning("ResumeWorker batch processing error", exc_info=res)
                elif res:
                    processed += 1
            return processed

    async def resume_once(self, execution_id: str) -> Optional[ParkedBatch]:
        """Explicitly inspect and advance one parked execution immediately."""
        async with self._tick_lock:
            batch = self.ledger.get(execution_id)
            if batch is None or batch.is_terminal():
                return batch
            await self._process_batch(batch)
            return self.ledger.get(execution_id)

    async def cancel_batch(self, execution_id: str, reason: str = "Cancelled by caller") -> Optional[ParkedBatch]:
        """Cancel a parked execution locally and best-effort upstream."""
        batch = self.ledger.get(execution_id)
        if batch is None:
            return None
        if batch.is_terminal():
            return batch

        if self.approval_client is not None and hasattr(self.approval_client, "cancel_approval"):
            for action in batch.actions:
                if action.approval_id and action.state not in {"COMPLETED", "DENIED", "EXPIRED", "CANCELLED"}:
                    try:
                        await self.approval_client.cancel_approval(action.approval_id, reason=reason)
                    except Exception:
                        logger.debug("Best-effort upstream cancel failed for %s", action.approval_id, exc_info=True)

        for action in batch.actions:
            if action.state not in {"COMPLETED", "DENIED", "EXPIRED", "CANCELLED"}:
                self.ledger.update_action(execution_id, action.tool_call_id, state="CANCELLED", error=reason)
        updated = self.ledger.update_state(execution_id, ParkedState.CANCELLED.value, resume_error=reason)
        await self._finalize_terminal(
            batch,
            outcome=ExecutionOutcome.CANCELLED,
            status=ExecutionStatus.CANCELLED,
            error_message=reason,
        )
        return updated

    async def _fetch_action_record(self, approval_id: str) -> Optional[dict[str, Any]]:
        if not approval_id or self.approval_client is None:
            return None
        if hasattr(self.approval_client, "get_approval"):
            return await self.approval_client.get_approval(approval_id)
        if hasattr(self.approval_client, "poll_once"):
            return await self.approval_client.poll_once(approval_id)
        return None

    async def _process_batch(self, batch: ParkedBatch) -> bool:
        if batch.is_terminal() or batch.state == ParkedState.RESUMING.value:
            return False

        now = datetime.now(timezone.utc)
        exp_dt = _parse_iso_dt(batch.expires_at) if False else _parse_iso_utc(batch.expires_at)
        if exp_dt is not None and exp_dt <= now:
            if hasattr(self.ledger, "mark_expired"):
                self.ledger.mark_expired(
                    batch.execution_id,
                    reason="Parked approval batch expired before human decision.",
                )
            else:
                for action in batch.actions:
                    if action.state == "PENDING_APPROVAL":
                        self.ledger.update_action(batch.execution_id, action.tool_call_id, state="EXPIRED")
                self.ledger.update_state(
                    batch.execution_id,
                    ParkedState.EXPIRED.value,
                    resume_error="Parked approval batch expired before human decision.",
                )
            self._log_batch(logging.INFO, "Parked batch expired", batch, state=ParkedState.EXPIRED.value)
            await self._finalize_terminal(
                batch,
                outcome=ExecutionOutcome.APPROVAL_EXPIRED,
                status=ExecutionStatus.BLOCKED,
                error_message="Approval request expired before decision.",
            )
            # Flush expired batch from ledger to prevent pile-up
            if hasattr(self.ledger, "delete"):
                self.ledger.delete(batch.execution_id)
            return True

        records: dict[str, dict[str, Any]] = {}
        pending_actions = [
            action
            for action in batch.actions
            if action.state not in {"COMPLETED", "FAILED", "DENIED", "EXPIRED", "CANCELLED"}
        ]
        if pending_actions:
            async def _fetch_one(act: Any) -> tuple[str, Optional[dict[str, Any]]]:
                try:
                    return act.tool_call_id, await self._fetch_action_record(act.approval_id)
                except Exception:
                    logger.debug("Approval status poll failed for %s", act.approval_id, exc_info=True)
                    return act.tool_call_id, None

            fetched_pairs = await asyncio.gather(*(_fetch_one(a) for a in pending_actions))
            for tc_id, rec in fetched_pairs:
                if isinstance(rec, dict):
                    records[tc_id] = rec

        if not records and all(a.state == "PENDING_APPROVAL" for a in batch.actions):
            return False

        terminal_outcome_map = {
            "DENIED": (ParkedState.DENIED.value, ExecutionOutcome.APPROVAL_DENIED),
            "REJECTED": (ParkedState.DENIED.value, ExecutionOutcome.APPROVAL_DENIED),
            "EXPIRED": (ParkedState.EXPIRED.value, ExecutionOutcome.APPROVAL_EXPIRED),
            "TIMED_OUT": (ParkedState.EXPIRED.value, ExecutionOutcome.APPROVAL_EXPIRED),
            "CANCELLED": (ParkedState.CANCELLED.value, ExecutionOutcome.CANCELLED),
        }

        grants_by_tc: dict[str, ApprovalGrant] = {}
        approved_count = 0

        for action in batch.actions:
            if action.state in {"APPROVED", "COMPLETED"} and action.grant:
                try:
                    grants_by_tc[action.tool_call_id] = ApprovalGrant.from_backend_record(
                        {"receipt": action.grant},
                        public_keys=self.approval_public_keys,
                    )
                    approved_count += 1
                    continue
                except Exception:
                    pass

            rec = records.get(action.tool_call_id)
            if not rec:
                continue
            raw_status = str(rec.get("status") or "PENDING").strip().upper()
            if raw_status in terminal_outcome_map:
                park_state, outcome = terminal_outcome_map[raw_status]
                reason = str(rec.get("decision_reason") or f"Approval {raw_status.lower()}: {action.tool_name}")
                self.ledger.update_action(batch.execution_id, action.tool_call_id, state=park_state, error=reason)
                self.ledger.update_state(batch.execution_id, park_state, resume_error=reason)
                await self._finalize_terminal(
                    batch,
                    outcome=outcome,
                    status=ExecutionStatus.CANCELLED if park_state == "CANCELLED" else ExecutionStatus.BLOCKED,
                    error_message=reason,
                )
                return True

            if raw_status == "APPROVED":
                try:
                    grant = self._verify_action_grant(batch, action, rec)
                except ApprovalIntegrityError as integrity_err:
                    msg = f"Approval receipt integrity verification failed: {integrity_err}"
                    self.ledger.update_action(batch.execution_id, action.tool_call_id, state="FAILED", error=msg)
                    self.ledger.update_state(batch.execution_id, ParkedState.RESUME_FAILED.value, resume_error=msg)
                    await self._finalize_terminal(
                        batch,
                        outcome=ExecutionOutcome.FAILED,
                        status=ExecutionStatus.FAILED,
                        error_message=msg,
                    )
                    return True
                grants_by_tc[action.tool_call_id] = grant
                approved_count += 1
                self.ledger.update_action(
                    batch.execution_id,
                    action.tool_call_id,
                    state="APPROVED",
                    grant=dict(grant.receipt),
                )

        if approved_count < len(batch.actions):
            if approved_count > 0 and batch.state != "PARTIALLY_APPROVED":
                self.ledger.update_state(batch.execution_id, "PARTIALLY_APPROVED")
                return True
            return False

        if hasattr(self.ledger, "claim_lease"):
            claimed = self.ledger.claim_lease(
                batch.execution_id,
                owner=self._worker_id,
                ttl_seconds=self.lease_ttl_seconds,
            )
        else:
            claimed = self.ledger.claim_for_resume(batch.execution_id)
        if not claimed:
            return False

        self._log_batch(logging.INFO, "Claimed parked batch lease", batch, state=ParkedState.RESUMING.value)
        return await self._execute_claimed_resume(batch, grants_by_tc)

    def _verify_action_grant(
        self,
        batch: ParkedBatch,
        action: Any,
        record: dict[str, Any],
    ) -> ApprovalGrant:
        if (
            action.approval_kind == ApprovalKind.SECURITY_OVERRIDE.value
            and not self.security_override_enabled
        ):
            raise ApprovalIntegrityError(
                "SECURITY_OVERRIDE receipt rejected because security_override_enabled is False on this runtime."
            )
        effective_keys = self.approval_public_keys or getattr(
            self.approval_client, "approval_public_keys", None
        )
        grant = ApprovalGrant.from_backend_record(
            record,
            public_keys=effective_keys,
        )
        grant.verify_against(
            action.tool_name,
            action.args if isinstance(action.args, dict) else {},
            execution_id=batch.execution_id,
            tool_call_id=action.tool_call_id,
            expected_nonce=action.client_nonce,
            expected_session_id=batch.session_id,
            public_keys=effective_keys,
            expected_approval_kind=action.approval_kind,
            expected_action_scope=action.action_scope,
            expected_prompt_hash=action.prompt_hash,
        )
        if action.approval_kind == ApprovalKind.POLICY_OVERRIDE.value:
            rcp_kind = str(grant.receipt.get("approval_kind") or action.approval_kind).upper()
            if rcp_kind not in {ApprovalKind.POLICY_OVERRIDE.value, ApprovalKind.TOOL_APPROVAL.value}:
                raise ApprovalIntegrityError(f"Mismatched approval_kind on receipt: {rcp_kind}")
        if action.approval_kind == ApprovalKind.SECURITY_OVERRIDE.value:
            rcp_kind = str(grant.receipt.get("approval_kind") or "").upper()
            if rcp_kind != ApprovalKind.SECURITY_OVERRIDE.value:
                raise ApprovalIntegrityError("Missing SECURITY_OVERRIDE approval_kind on signed receipt.")
            if not grant.receipt.get("override_acknowledged"):
                raise ApprovalIntegrityError("SECURITY_OVERRIDE receipt missing override_acknowledged.")
        return grant

    async def _execute_claimed_resume(
        self,
        batch: ParkedBatch,
        grants_by_tc: dict[str, ApprovalGrant],
    ) -> bool:
        parent_approval_ids = [a.approval_id for a in batch.actions if a.approval_id]
        await self._report_resume_state(batch, "RESUMING")
        if self.resume_handler is None:
            logger.debug("ResumeWorker claimed %s but no resume_handler is attached yet", batch.execution_id)
            return True

        async def _heartbeat() -> None:
            interval = max(1.0, self.lease_ttl_seconds / 3.0)
            while True:
                await asyncio.sleep(interval)
                if hasattr(self.ledger, "renew_lease"):
                    try:
                        self.ledger.renew_lease(
                            batch.execution_id,
                            owner=self._worker_id,
                            ttl_seconds=self.lease_ttl_seconds,
                        )
                    except Exception:
                        logger.debug("Lease heartbeat failed for %s", batch.execution_id, exc_info=True)

        hb_task = asyncio.create_task(_heartbeat())
        try:
            outcome_data = await self.resume_handler(batch, grants_by_tc)
        except Exception as exc:
            err_msg = str(exc) or type(exc).__name__
            logger.warning("Resume handler failed for %s: %s", batch.execution_id, err_msg, exc_info=True)
            self.ledger.update_state(batch.execution_id, ParkedState.RESUME_FAILED.value, resume_error=err_msg)
            if hasattr(self.ledger, "release_lease"):
                self.ledger.release_lease(batch.execution_id, owner=self._worker_id)
            await self._report_resume_state(batch, "FAILED", error=err_msg)
            await self._finalize_terminal(
                batch,
                outcome=ExecutionOutcome.FAILED,
                status=ExecutionStatus.FAILED,
                error_message=err_msg,
            )
            return True
        finally:
            hb_task.cancel()
            try:
                await hb_task
            except asyncio.CancelledError:
                pass

        result_state = str(outcome_data.get("state") or ParkedState.RESUMED.value)
        if result_state == "CHILD_PENDING":
            next_batch = outcome_data.get("next_batch")
            if isinstance(next_batch, ParkedBatch):
                next_batch.state = ParkedState.PENDING.value
                self.ledger.save(next_batch)
            else:
                self.ledger.update_state(batch.execution_id, ParkedState.PENDING.value)
            if hasattr(self.ledger, "release_lease"):
                self.ledger.release_lease(batch.execution_id, owner=self._worker_id)
            report_ids = outcome_data.get("parent_approval_ids") or parent_approval_ids
            await self._report_resume_state(batch, "CHILD_PENDING", approval_ids=report_ids)
            return True

        if result_state in {ParkedState.RESUMED.value, "COMPLETED"}:
            if hasattr(self.ledger, "mark_resumed"):
                self.ledger.mark_resumed(batch.execution_id, owner=self._worker_id)
            else:
                self.ledger.update_state(batch.execution_id, ParkedState.RESUMED.value)
            self._log_batch(logging.INFO, "Parked batch resumed", batch, state=ParkedState.RESUMED.value)
            await self._report_resume_state(batch, "COMPLETED")
            output = outcome_data.get("output")
            if self.session_transcript is not None and batch.prompt:
                self.session_transcript.commit_turn(batch.session_id, batch.prompt, output or "")
            await self._finalize_terminal(
                batch,
                outcome=ExecutionOutcome.SUCCESS,
                status=ExecutionStatus.SUCCESS,
                output=output,
                tool_telemetry=outcome_data.get("tool_telemetry"),
                extra_summary=outcome_data.get("extra_summary"),
            )
            return True

        err_msg = str(outcome_data.get("error") or "Resumed execution failed.")
        self.ledger.update_state(batch.execution_id, ParkedState.RESUME_FAILED.value, resume_error=err_msg)
        if hasattr(self.ledger, "release_lease"):
            self.ledger.release_lease(batch.execution_id, owner=self._worker_id)
        await self._report_resume_state(batch, "FAILED", error=err_msg)
        await self._finalize_terminal(
            batch,
            outcome=ExecutionOutcome.FAILED,
            status=ExecutionStatus.FAILED,
            error_message=err_msg,
        )
        return True

    async def _report_resume_state(
        self,
        batch: ParkedBatch,
        state: str,
        *,
        error: Optional[str] = None,
        approval_ids: Optional[list[str]] = None,
    ) -> None:
        if self.approval_client is None or not hasattr(self.approval_client, "mark_resume_state"):
            return
        targets = approval_ids if approval_ids is not None else [a.approval_id for a in batch.actions if a.approval_id]
        for approval_id in targets:
            if not approval_id:
                continue
            try:
                await self.approval_client.mark_resume_state(
                    approval_id,
                    state=state,
                    error=error,
                )
            except Exception:
                logger.debug("Best-effort mark_resume_state failed for %s", approval_id, exc_info=True)

    async def _finalize_terminal(
        self,
        batch: ParkedBatch,
        *,
        outcome: ExecutionOutcome,
        status: ExecutionStatus,
        output: Any = None,
        error_message: Optional[str] = None,
        tool_telemetry: Optional[list[dict[str, Any]]] = None,
        extra_summary: Optional[dict[str, Any]] = None,
    ) -> None:
        if hasattr(self.ledger, "release_resume_lease"):
            try:
                self.ledger.release_resume_lease(batch.execution_id)
            except Exception:
                logger.debug("Failed releasing resume lease for %s", batch.execution_id, exc_info=True)
        if self.on_terminal is not None:
            try:
                await self.on_terminal(batch, outcome, status.value)
            except Exception:
                logger.debug("on_terminal callback failed", exc_info=True)

        if self.execution_store is None:
            return
        try:
            report = self.execution_store.load(batch.execution_id)
        except Exception:
            report = None
        if report is None:
            return

        from ..models import BlockKind
        from ..observability.models import ErrorReport, ExecutionReport, ToolCallRecord

        if isinstance(report, dict):
            report = ExecutionReport.from_dict(report)

        now_iso = datetime.now(timezone.utc).isoformat()
        report.status = status
        report.outcome = outcome
        if error_message:
            report.error = ErrorReport(
                type=outcome.value,
                message=error_message,
                failure_reason=error_message,
            )
            if status != ExecutionStatus.SUCCESS:
                report.governance.decision = "DENY"
                report.governance.authorization_result = "FAIL"
                report.governance.failure_reason = error_message
                if outcome in (ExecutionOutcome.APPROVAL_DENIED, ExecutionOutcome.APPROVAL_EXPIRED):
                    report.governance.approval_status = (
                        "DENIED" if outcome == ExecutionOutcome.APPROVAL_DENIED else "EXPIRED"
                    )
        if status == ExecutionStatus.SUCCESS:
            report.error = ErrorReport()
            report.block_kind = BlockKind.NONE
            report.governance.decision = "ALLOW"
            report.governance.authorization_result = "PASS"
            report.governance.policy_result = "PASS"
            report.governance.approval_status = "APPROVED"
            report.governance.failure_reason = None
            report.security.approval_given = True
            report.security.security_block = False
            report.summary.resumable = False
            report.summary.parked_batch_id = batch.batch_id
            report.resumed_from_parked_id = batch.batch_id
            if output is not None:
                report.output = str(output)
        if tool_telemetry:
            existing_ids = {getattr(t, "tool_call_id", None) for t in (report.tool_calls or [])}
            for entry in tool_telemetry:
                tc_id = entry.get("tool_call_id")
                if tc_id and tc_id in existing_ids:
                    for existing in report.tool_calls:
                        if getattr(existing, "tool_call_id", None) == tc_id:
                            existing.status = entry.get("status", existing.status)
                            existing.output_summary = entry.get("output_summary", existing.output_summary)
                            existing.error = entry.get("error", existing.error)
                            existing.approval_id = entry.get("approval_id", existing.approval_id)
                            existing.approval_status = entry.get("approval_status", existing.approval_status)
                            existing.approved_by = entry.get("approved_by", existing.approved_by)
                            existing.approved_at = entry.get("approved_at", existing.approved_at)
                            existing.receipt_key_id = entry.get("receipt_key_id", existing.receipt_key_id)
                            existing.receipt_algorithm = entry.get("receipt_algorithm", existing.receipt_algorithm)
                            existing.receipt_signature = entry.get("receipt_signature", existing.receipt_signature)
                            break
                else:
                    report.tool_calls.append(
                        ToolCallRecord(
                            tool_call_id=entry.get("tool_call_id"),
                            tool=entry.get("tool", "unknown"),
                            category=entry.get("category", "general"),
                            status=entry.get("status", "SUCCESS"),
                            started_at=entry.get("started_at", now_iso),
                            finished_at=entry.get("finished_at", now_iso),
                            duration_ms=float(entry.get("duration_ms") or 0.0),
                            retry_count=int(entry.get("retry_count") or 0),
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
                        )
                    )
        if extra_summary and hasattr(report, "planner"):
            for k, v in extra_summary.items():
                if hasattr(report.summary, k):
                    setattr(report.summary, k, v)

        report.summary.outcome = outcome.value
        report.add_timeline_event("Runtime", f"Parked Execution Finalized ({outcome.value})")
        report.ensure_consistency()
        report.build_execution_graph()
        report.compute_governance_score()
        report.compute_summary()

        try:
            import inspect
            if hasattr(self.execution_store, "save_and_wait"):
                fn = self.execution_store.save_and_wait
                if inspect.iscoroutinefunction(fn):
                    await fn(report)
                else:
                    await asyncio.to_thread(fn, report)
            else:
                fn = self.execution_store.save
                if inspect.iscoroutinefunction(fn):
                    await fn(report)
                else:
                    await asyncio.to_thread(fn, report)
        except Exception:
            logger.warning("Failed to persist finalized parked report %s", batch.execution_id, exc_info=True)
