"""HTTP routers for Dashboard and SDK HITL approval workflows."""

from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Body, Depends, Header, Query, Response, status
from pydantic import BaseModel

from app.database import get_database
from app.middleware.sdk_auth_middleware import get_sdk_context
from app.models import (
    ApprovalDecisionRequest,
    ApprovalResumeStateRequest,
    SDKApprovalCreate,
)
from app.services.idempotency_service import (
    compute_request_hash,
    get_idempotent_response,
    record_idempotent_response,
)
from app.services.approval_service import (
    cancel_approval,
    cancel_approval_for_user,
    cancel_session_approvals,
    create_approval_request,
    decide_approval,
    get_approval_for_sdk,
    get_approval_for_user,
    get_approval_public_keys_payload,
    get_pending_count,
    list_approvals,
    mark_resume_state,
)
from app.services.auth_service import get_current_user

router = APIRouter(prefix="/api/approvals", tags=["approvals"])
sdk_router = APIRouter(prefix="/api/sdk/approvals", tags=["sdk_approvals"])


class _CancelBody(BaseModel):
    reason: Optional[str] = None


class _CancelSessionBody(BaseModel):
    execution_id: Optional[str] = None
    session_id: Optional[str] = None
    reason: str = "Session cancelled"


# --- Dashboard Endpoints ---


@router.get("")
async def list_dashboard_approvals(
    workspace_id: Optional[str] = None,
    project_id: Optional[str] = None,
    execution_id: Optional[str] = None,
    status_filter: Optional[str] = Query(default=None, alias="status"),
    approval_kind: Optional[str] = None,
    risk_level: Optional[str] = None,
    search: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    db = get_database()
    return await list_approvals(
        db,
        user=user,
        workspace_id=workspace_id,
        project_id=project_id,
        execution_id=execution_id,
        status_filter=status_filter,
        approval_kind=approval_kind,
        risk_level=risk_level,
        search=search,
        page=page,
        limit=limit,
    )


@router.get("/count")
async def get_dashboard_pending_count(
    workspace_id: Optional[str] = None,
    project_id: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    db = get_database()
    return await get_pending_count(
        db,
        user=user,
        workspace_id=workspace_id,
        project_id=project_id,
    )


@router.get("/{approval_id}")
async def get_dashboard_approval_detail(
    approval_id: str,
    user: dict = Depends(get_current_user),
):
    db = get_database()
    return await get_approval_for_user(db, approval_id=approval_id, user=user)


@router.post("/{approval_id}/decision")
async def submit_approval_decision(
    approval_id: str,
    decision_in: ApprovalDecisionRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(get_current_user),
):
    db = get_database()
    return await decide_approval(
        db,
        approval_id=approval_id,
        decision_in=decision_in,
        user=user,
        idempotency_key=idempotency_key,
    )


@router.post("/{approval_id}/cancel")
async def cancel_dashboard_approval(
    approval_id: str,
    body: Optional[_CancelBody] = Body(default=None),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(get_current_user),
):
    db = get_database()
    req_hash = compute_request_hash({"approval_id": approval_id, "reason": body.reason if body else None})
    if idempotency_key:
        cached = await get_idempotent_response(
            db,
            scope_id=user["user_id"],
            resource=f"cancel_approval:{approval_id}",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
        )
        if cached is not None:
            return cached
    res = await cancel_approval_for_user(
        db,
        approval_id=approval_id,
        user=user,
        reason=body.reason if body else None,
    )
    if idempotency_key:
        await record_idempotent_response(
            db,
            scope_id=user["user_id"],
            resource=f"cancel_approval:{approval_id}",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_body=res,
        )
    return res


# --- SDK Endpoints ---


@sdk_router.post("", status_code=status.HTTP_201_CREATED)
async def sdk_create_approval(
    payload: SDKApprovalCreate,
    response: Response,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    sdk_context: dict = Depends(get_sdk_context),
):
    if idempotency_key and not payload.idempotency_key:
        payload.idempotency_key = idempotency_key.strip()
    db = get_database()
    record, created = await create_approval_request(db, payload=payload, sdk_context=sdk_context)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return record


@sdk_router.post("/cancel-session")
async def sdk_cancel_session_approvals(
    body: _CancelSessionBody,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    sdk_context: dict = Depends(get_sdk_context),
):
    db = get_database()
    req_hash = compute_request_hash(body.model_dump() if hasattr(body, "model_dump") else {"execution_id": body.execution_id, "session_id": body.session_id, "reason": body.reason})
    if idempotency_key:
        cached = await get_idempotent_response(
            db,
            scope_id=sdk_context["project_id"],
            resource="cancel_session_approvals",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
        )
        if cached is not None:
            return cached
    cancelled = await cancel_session_approvals(
        db,
        project_id=sdk_context["project_id"],
        execution_id=body.execution_id,
        session_id=body.session_id,
        reason=body.reason,
    )
    res = {"cancelled": cancelled}
    if idempotency_key:
        await record_idempotent_response(
            db,
            scope_id=sdk_context["project_id"],
            resource="cancel_session_approvals",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_body=res,
        )
    return res


@sdk_router.get("/public-keys")
async def sdk_get_approval_public_keys(
    sdk_context: dict = Depends(get_sdk_context),
):
    """Return Ed25519 verification public keys so authenticated SDKs verify receipts without manual key setup."""
    _ = sdk_context
    return get_approval_public_keys_payload()


@sdk_router.get("/{approval_id}")
async def sdk_get_approval(
    approval_id: str,
    sdk_context: dict = Depends(get_sdk_context),
):
    db = get_database()
    return await get_approval_for_sdk(db, approval_id=approval_id, sdk_context=sdk_context)


@sdk_router.post("/{approval_id}/cancel")
async def sdk_cancel_approval(
    approval_id: str,
    body: Optional[_CancelBody] = Body(default=None),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    sdk_context: dict = Depends(get_sdk_context),
):
    db = get_database()
    req_hash = compute_request_hash({"approval_id": approval_id, "reason": body.reason if body else None})
    if idempotency_key:
        cached = await get_idempotent_response(
            db,
            scope_id=sdk_context["project_id"],
            resource=f"sdk_cancel_approval:{approval_id}",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
        )
        if cached is not None:
            return cached
    res = await cancel_approval(
        db,
        approval_id=approval_id,
        sdk_context=sdk_context,
        reason=body.reason if body else None,
    )
    if idempotency_key:
        await record_idempotent_response(
            db,
            scope_id=sdk_context["project_id"],
            resource=f"sdk_cancel_approval:{approval_id}",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_body=res,
        )
    return res


@sdk_router.post("/{approval_id}/resume-state")
async def sdk_update_resume_state(
    approval_id: str,
    body: ApprovalResumeStateRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    sdk_context: dict = Depends(get_sdk_context),
):
    db = get_database()
    req_hash = compute_request_hash({"approval_id": approval_id, "state": body.state, "error": body.error})
    if idempotency_key:
        cached = await get_idempotent_response(
            db,
            scope_id=sdk_context["project_id"],
            resource=f"resume_state:{approval_id}",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
        )
        if cached is not None:
            return cached
    res = await mark_resume_state(
        db,
        approval_id=approval_id,
        state_req=body,
        sdk_context=sdk_context,
    )
    if idempotency_key:
        await record_idempotent_response(
            db,
            scope_id=sdk_context["project_id"],
            resource=f"resume_state:{approval_id}",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_body=res,
        )
    return res
