from fastapi import HTTPException
from app.database import get_database
from app.services.metrics_service import increment_outcome, record_metric
from datetime import datetime, timezone
import uuid

ALLOWED_STATUSES = {"SUCCESS", "FAILED", "BLOCKED", "PARKED", "CANCELLED", "KILLED", "PENDING"}
ALLOWED_OUTCOMES = {
    "PENDING",
    "SUCCESS",
    "FAILED",
    "SECURITY_BLOCK",
    "POLICY_VIOLATION",
    "APPROVAL_REQUIRED",
    "APPROVAL_DENIED",
    "APPROVAL_EXPIRED",
    "CANCELLED",
    "KILLED",
}


def derive_outcome(report: dict) -> str:
    """Derive canonical ExecutionOutcome from structured report fields or legacy statuses."""
    summary = report.get("summary") or {}
    explicit = summary.get("outcome") or report.get("outcome")
    if explicit in ALLOWED_OUTCOMES and explicit != "PENDING":
        return str(explicit)

    status_val = str(report.get("status") or summary.get("status") or "PENDING").upper()
    security = report.get("security") or {}
    governance = report.get("governance") or {}
    error = report.get("error") or {}

    if status_val == "PARKED":
        return "APPROVAL_REQUIRED"
    if status_val == "SUCCESS":
        return "SUCCESS"
    if status_val == "KILLED":
        return "KILLED"
    if status_val == "CANCELLED":
        return "CANCELLED"
    if status_val == "FAILED":
        if error.get("type") in ("PromptValidationError", "SecurityBlockError") or security.get("security_block"):
            return "SECURITY_BLOCK"
        return "FAILED"
    if status_val == "BLOCKED":
        if security.get("security_block") or error.get("type") in ("PromptValidationError", "SecurityBlockError"):
            return "SECURITY_BLOCK"
        apr_status = str(governance.get("approval_status") or "").upper()
        if apr_status == "DENIED":
            return "APPROVAL_DENIED"
        if apr_status == "EXPIRED":
            return "APPROVAL_EXPIRED"
        if governance.get("approval_required") or governance.get("decision") == "APPROVAL_REQUIRED":
            return "APPROVAL_REQUIRED"
        if governance.get("policy_result") == "VIOLATION" or security.get("policy_violations"):
            return "POLICY_VIOLATION"
        return "POLICY_VIOLATION"
    return "PENDING"


def derive_display_model(report: dict, outcome: str) -> str:
    """Resolve UI display model without falling back to stale hardcodes."""
    summary = report.get("summary") or {}
    planner = report.get("planner") or {}
    status_val = str(report.get("status") or summary.get("status") or "").upper()

    if outcome in (
        "SECURITY_BLOCK",
        "POLICY_VIOLATION",
        "APPROVAL_DENIED",
        "APPROVAL_EXPIRED",
        "KILLED",
        "CANCELLED",
    ):
        return "Aegis"
    explicit = summary.get("display_model")
    if explicit and str(explicit).lower() != "unknown":
        return str(explicit)
    model = planner.get("model")
    if model and str(model).lower() != "unknown":
        return str(model)
    if outcome == "APPROVAL_REQUIRED" or status_val in ("BLOCKED", "PARKED", "KILLED"):
        return "Aegis"
    return "Aegis"


def validate_report(report: dict, project_id: str) -> None:
    context = report.get("context")
    if not isinstance(context, dict):
        context = {}
        report["context"] = context

    # Always enforce the authenticated project_id from JWT token context
    context["project_id"] = project_id

    execution_id = context.get("execution_id")
    if not execution_id:
        execution_id = str(uuid.uuid4())
        context["execution_id"] = execution_id

    summary = report.get("summary")
    if not isinstance(summary, dict):
        summary = {}
        report["summary"] = summary

    raw_status = report.get("status") or summary.get("status") or "SUCCESS"
    status = str(raw_status).upper()
    if status not in ALLOWED_STATUSES:
        report["_schema_error"] = f"Invalid execution status coerced to FAILED: {raw_status!r}"
        status = "FAILED"
    summary["status"] = status
    report["status"] = status

    outcome = derive_outcome(report)
    summary["outcome"] = outcome
    report["outcome"] = outcome
    if not summary.get("display_model"):
        summary["display_model"] = derive_display_model(report, outcome)
    if not summary.get("block_kind"):
        summary["block_kind"] = report.get("block_kind") or "NONE"


async def store_report(report: dict, workspace_id: str, key_id: str) -> str:
    db = get_database()
    project_id = report["context"]["project_id"]
    execution_id = report["context"]["execution_id"]

    # Always pin tenant identity from the authenticated SDK context.
    report["context"]["workspace_id"] = workspace_id
    report["_schema_version"] = "3.1"

    top_status = report.get("status") or (report.get("summary") or {}).get("status") or "FAILED"
    report["status"] = top_status
    if isinstance(report.get("summary"), dict):
        report["summary"]["status"] = top_status

    scope_filter = {
        "context.project_id": project_id,
        "context.execution_id": execution_id,
    }
    existing = await db.execution_reports.find_one(scope_filter)
    outcome_val = derive_outcome(report)
    block_kind_val = (report.get("summary") or {}).get("block_kind") or report.get("block_kind") or "NONE"
    schema_retries = int((report.get("planner") or {}).get("tool_schema_retries") or 0)
    if existing:
        report["_updated_at"] = datetime.now(timezone.utc).isoformat() + "Z"
        await db.execution_reports.update_one(
            scope_filter,
            {"$set": report},
        )
        increment_outcome(outcome_val, block_kind=block_kind_val, status=top_status)
        if schema_retries > 0:
            record_metric("planner.tool_schema_retries", value=schema_retries)
        return execution_id

    # Inject backend metadata
    report["_ingested_at"] = datetime.now(timezone.utc).isoformat() + "Z"
    report["_ingested_by"] = key_id

    # Store
    await db.execution_reports.insert_one(report)
    increment_outcome(outcome_val, block_kind=block_kind_val, status=top_status)
    if schema_retries > 0:
        record_metric("planner.tool_schema_retries", value=schema_retries)

    return execution_id


def get_report_summary(report: dict) -> dict:
    summary = report.get("summary", {}) or {}
    context = report.get("context", {}) or {}
    audit = report.get("audit", {}) or {}
    layer1 = report.get("layer1", {}) or {}
    metrics = report.get("metrics", {}) or {}
    planner = report.get("planner", {}) or {}
    governance = report.get("governance", {}) or {}
    security = report.get("security", {}) or {}
    gov_score = report.get("governance_score")

    prompt_str = report.get("prompt") or layer1.get("detected_intent") or (f"Execution: {context.get('execution_id', '')[:8]}" if context.get('execution_id') else "Agent Execution")
    outcome = derive_outcome(report)
    status_val = report.get("status") or summary.get("status") or "SUCCESS"
    display_model = derive_display_model(report, outcome)
    score_val = (
        gov_score.get("score")
        if isinstance(gov_score, dict) and gov_score.get("score") is not None
        else (summary.get("governance") if isinstance(summary.get("governance"), (int, float)) else 100)
    )

    return {
        "execution_id": context.get("execution_id"),
        "status": status_val,
        "outcome": outcome,
        "block_kind": summary.get("block_kind") or report.get("block_kind") or "NONE",
        "approval_kind": summary.get("approval_kind") or report.get("approval_kind"),
        "approval_status": summary.get("approval_status") or governance.get("approval_status") or "NONE",
        "resumable": bool(summary.get("resumable") or status_val == "PARKED"),
        "parked_batch_id": summary.get("parked_batch_id") or report.get("parked_batch_id"),
        "resumed_from_parked_id": report.get("resumed_from_parked_id"),
        "display_model": display_model,
        "model": display_model,
        "violation": bool(
            summary.get("violation")
            or outcome == "POLICY_VIOLATION"
            or governance.get("policy_result") == "VIOLATION"
            or bool(security.get("policy_violations"))
        ),
        "risk_level": layer1.get("risk_level") or summary.get("risk_level") or "LOW",
        "governance": score_val,
        "duration_ms": metrics.get("performance", {}).get("total_latency_ms") or summary.get("duration_ms") or 0,
        "tools_used": summary.get("tools_used") or [],
        "created_at": audit.get("created_at") or report.get("created_at") or datetime.now(timezone.utc).isoformat(),
        "summary": prompt_str,
        "tokens_used": planner.get("total_tokens") or metrics.get("cost", {}).get("total_tokens") or 0,
    }
