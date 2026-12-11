from datetime import datetime, timezone
import re
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status

from app.database import get_database
from app.middleware.sdk_auth_middleware import get_sdk_context
from app.services.access_service import (
    list_accessible_workspace_ids,
    verify_project_access,
)
from app.services.auth_service import get_current_user
from app.services.idempotency_service import (
    compute_request_hash,
    get_idempotent_response,
    record_idempotent_response,
)
from app.services.execution_service import (
    derive_display_model,
    derive_outcome,
    get_report_summary,
    store_report,
    validate_report,
)

router = APIRouter(prefix="/api/executions", tags=["executions"])
sdk_router = APIRouter(prefix="/api/sdk/executions", tags=["sdk_executions"])

# --- SDK Endpoints ---

@sdk_router.post("", status_code=status.HTTP_201_CREATED)
async def upload_execution_report(
    report: dict,
    response: Response,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    x_idempotency_key: Optional[str] = Header(default=None, alias="X-Idempotency-Key"),
    sdk_context: dict = Depends(get_sdk_context),
):
    project_id = sdk_context["project_id"]
    workspace_id = sdk_context["workspace_id"]
    key_id = sdk_context["key_id"]
    eff_idem_key = (idempotency_key or x_idempotency_key or "").strip() or None

    db = get_database()
    req_hash = compute_request_hash(report)
    if eff_idem_key:
        cached = await get_idempotent_response(
            db,
            scope_id=project_id,
            resource="execution_ingest",
            idempotency_key=eff_idem_key,
            request_hash=req_hash,
        )
        if cached is not None:
            response.status_code = status.HTTP_200_OK
            return cached
        report["idempotency_key"] = eff_idem_key

    validate_report(report, project_id)

    execution_id = await store_report(report, workspace_id, key_id)
    
    # Broadcast to dashboard via websocket (Phase 9 integration)
    summary = get_report_summary(report)
    try:
        from app.routers.websocket import emit_workspace_event, manager
        if summary.get("status") == "PARKED":
            ev_type = "execution.parked"
        elif summary.get("resumed_from_parked_id"):
            ev_type = "execution.resumed"
        else:
            ev_type = "execution.outcome"

        await manager.broadcast_to_project(project_id, {
            "type": "new_execution",
            "execution": summary,
        })
        await manager.broadcast_to_project(project_id, {
            "type": ev_type,
            "execution": summary,
        })
        await emit_workspace_event(workspace_id, {
            "type": ev_type,
            "execution": summary,
        })
    except Exception:
        pass
    
    res_body = {"execution_id": execution_id, "stored_at": datetime.now(timezone.utc).isoformat() + "Z"}
    if eff_idem_key:
        await record_idempotent_response(
            db,
            scope_id=project_id,
            resource="execution_ingest",
            idempotency_key=eff_idem_key,
            request_hash=req_hash,
            response_body=res_body,
            status_code=status.HTTP_201_CREATED,
        )
    return res_body

# --- Dashboard Endpoints ---

@router.get("")
async def list_executions(
    project_id: str,
    filter_status: Optional[str] = None,
    filter_outcome: Optional[str] = None,
    risk_level: Optional[str] = None,
    search: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    db = get_database()
    await verify_project_access(db, project_id, user)

    query: dict = {"context.project_id": project_id}
    if filter_status:
        query["status"] = filter_status
    if filter_outcome:
        norm_outcome = filter_outcome.strip().upper()
        if norm_outcome == "APPROVAL_REQUIRED":
            query["$or"] = [
                {"summary.outcome": "APPROVAL_REQUIRED"},
                {"status": "PARKED"},
                {"status": "BLOCKED", "governance.approval_required": True, "summary.outcome": None},
            ]
        elif norm_outcome == "SECURITY_BLOCK":
            query["$or"] = [
                {"summary.outcome": "SECURITY_BLOCK"},
                {"status": "BLOCKED", "security.security_block": True, "summary.outcome": None},
                {"status": "FAILED", "error.type": "PromptValidationError", "summary.outcome": None},
            ]
        elif norm_outcome == "POLICY_VIOLATION":
            query["$or"] = [
                {"summary.outcome": "POLICY_VIOLATION"},
                {"status": "BLOCKED", "governance.policy_result": "VIOLATION", "summary.outcome": None},
            ]
        else:
            query["$or"] = [
                {"summary.outcome": norm_outcome},
                {"status": norm_outcome, "summary.outcome": None},
            ]
    if risk_level:
        query["summary.risk_level"] = risk_level
    if search and search.strip():
        escaped = re.escape(search.strip())
        search_or = [
            {"context.execution_id": {"$regex": escaped, "$options": "i"}},
            {"context.agent_id": {"$regex": escaped, "$options": "i"}},
            {"prompt": {"$regex": escaped, "$options": "i"}},
            {"prompt_hash": {"$regex": escaped, "$options": "i"}},
            {"layer1.detected_intent": {"$regex": escaped, "$options": "i"}},
            {"tool_calls.tool_name": {"$regex": escaped, "$options": "i"}},
            {"tool_calls.args_hash": {"$regex": escaped, "$options": "i"}},
        ]
        if "$or" in query:
            query = {"$and": [query, {"$or": search_or}]}
        else:
            query["$or"] = search_or

    skip = (page - 1) * limit
    cursor = db.execution_reports.find(query).sort("audit.created_at", -1).skip(skip).limit(limit)

    total = await db.execution_reports.count_documents(query)

    executions = []
    async for doc in cursor:
        executions.append(get_report_summary(doc))

    return {
        "data": executions,
        "meta": {
            "total": total,
            "page": page,
            "limit": limit,
            "has_next": (skip + limit) < total,
        },
    }


@router.get("/{execution_id}")
async def get_execution_detail(
    execution_id: str,
    project_id: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    db = get_database()

    if project_id:
        await verify_project_access(db, project_id, user)
        report = await db.execution_reports.find_one({
            "context.project_id": project_id,
            "context.execution_id": execution_id,
        })
        if not report:
            raise HTTPException(status_code=404, detail="Execution report not found")
        report.pop("_id", None)
        _enrich_detail_report(report)
        return report

    workspace_ids = await list_accessible_workspace_ids(db, user)
    accessible_projects: list[str] = []
    if workspace_ids:
        async for proj in db.projects.find({"workspace_id": {"$in": workspace_ids}, "is_active": True}):
            accessible_projects.append(proj["_id"])

    if not accessible_projects:
        raise HTTPException(status_code=404, detail="Execution report not found")

    report = await db.execution_reports.find_one({
        "context.execution_id": execution_id,
        "context.project_id": {"$in": accessible_projects},
    })
    if not report:
        raise HTTPException(status_code=404, detail="Execution report not found")

    report.pop("_id", None)
    _enrich_detail_report(report)
    return report


def _enrich_detail_report(report: dict) -> None:
    """Ensure detail payloads expose canonical outcome & display_model for legacy records."""
    outcome = derive_outcome(report)
    display_model = derive_display_model(report, outcome)
    summary = report.setdefault("summary", {})
    summary.setdefault("status", report.get("status") or "SUCCESS")
    summary["outcome"] = outcome
    summary["display_model"] = display_model
    report.setdefault("outcome", outcome)
    planner = report.setdefault("planner", {})
    if outcome in ("SECURITY_BLOCK", "POLICY_VIOLATION", "APPROVAL_DENIED", "APPROVAL_EXPIRED") or (
        not planner.get("model") or str(planner.get("model")).lower() == "unknown"
    ):
        planner["model"] = display_model

@router.get("/{execution_id}/timeline")
async def get_execution_timeline(execution_id: str, user: dict = Depends(get_current_user)):
    report = await get_execution_detail(execution_id, user=user)
    return report.get("timeline", [])

@router.get("/{execution_id}/tool_calls")
async def get_execution_tool_calls(execution_id: str, user: dict = Depends(get_current_user)):
    report = await get_execution_detail(execution_id, user=user)
    return report.get("tool_calls", [])

@router.get("/{execution_id}/governance")
async def get_execution_governance(execution_id: str, user: dict = Depends(get_current_user)):
    report = await get_execution_detail(execution_id, user=user)
    return report.get("governance", {})

@router.get("/{execution_id}/metrics")
async def get_execution_metrics(execution_id: str, user: dict = Depends(get_current_user)):
    report = await get_execution_detail(execution_id, user=user)
    return report.get("metrics", {})
