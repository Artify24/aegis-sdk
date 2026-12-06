"""MongoDB-backed atomic HITL approval service for SDK and Dashboard endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
import re
from typing import Any, Optional
import uuid

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.config import settings
from app.models import ApprovalDecisionRequest, SDKApprovalCreate
from app.routers.websocket import emit_workspace_event
from app.services.access_service import (
    list_accessible_workspace_ids,
    verify_workspace_access,
)

logger = logging.getLogger(__name__)

MAX_PENDING_PER_PROJECT = 100
MAX_PENDING_PER_SESSION = 10
DEFAULT_APPROVAL_TTL_SECONDS = 300
MAX_APPROVAL_TTL_SECONDS = 900

_SENSITIVE_KEY_RE = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|credential|private[_-]?key|authorization)",
    re.IGNORECASE,
)
_SECRET_VAL_PATTERNS = (
    (re.compile(r"\b(gsk_|sk-|hf_|AIzaSy|nvapi-|pypi-|xox[baprs]-)[A-Za-z0-9_\-]{8,}"), "[REDACTED_KEY]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"-----BEGIN\s+[A-Z ]+KEY-----[\s\S]*?(?:-----END[^-]+-----|$)", re.IGNORECASE), "[REDACTED_KEY]"),
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return _as_utc(dt).isoformat().replace("+00:00", "Z")


def redact_args_preview(data: Any) -> Any:
    """Recursively mask sensitive keys/tokens and truncate long values for UI preview."""
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for k, v in data.items():
            key_str = str(k)
            if _SENSITIVE_KEY_RE.search(key_str):
                out[key_str] = "[REDACTED]"
            else:
                out[key_str] = redact_args_preview(v)
        return out
    if isinstance(data, list):
        return [redact_args_preview(item) for item in data[:25]]
    if isinstance(data, str):
        cleaned = data
        for pat, repl in _SECRET_VAL_PATTERNS:
            cleaned = pat.sub(repl, cleaned)
        if len(cleaned) > 300:
            return cleaned[:297] + "..."
        return cleaned
    return data


def compute_receipt_signature(receipt: dict[str, Any]) -> str:
    """Compute HMAC-SHA256 signature binding decision receipt to the exact action."""
    secret = (settings.APPROVAL_RECEIPT_SECRET or settings.JWT_SECRET).encode("utf-8")
    canonical = "|".join([
        str(receipt["approval_id"]),
        str(receipt["execution_id"]),
        str(receipt["session_id"]),
        str(receipt["tool_call_id"]),
        str(receipt["tool_name"]),
        str(receipt["args_hash"]),
        str(receipt["client_nonce"]),
        str(receipt["project_id"]),
        str(receipt["workspace_id"]),
        str(receipt["decided_by"]),
        str(receipt["decided_at"]),
        str(receipt["expires_at"]),
    ])
    return hmac.new(secret, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def _build_receipt(doc: dict[str, Any], user: dict[str, Any], decided_at: datetime) -> dict[str, Any]:
    receipt = {
        "approval_id": doc["approval_id"],
        "execution_id": doc["execution_id"],
        "session_id": doc["session_id"],
        "tool_call_id": doc["tool_call_id"],
        "tool_name": doc["tool_name"],
        "args_hash": doc["args_hash"],
        "client_nonce": doc["client_nonce"],
        "project_id": doc["project_id"],
        "workspace_id": doc["workspace_id"],
        "decided_by": user["user_id"],
        "decided_by_email": user.get("email"),
        "decided_at": _iso_utc(decided_at) or "",
        "expires_at": _iso_utc(doc["expires_at"]) or "",
    }
    receipt["signature"] = compute_receipt_signature(receipt)
    return receipt


def serialize_approval(doc: dict[str, Any], *, now: Optional[datetime] = None) -> dict[str, Any]:
    """Serialize a MongoDB approval document into a clean JSON-safe response dict."""
    now = now or _utc_now()
    expires_at = _as_utc(doc["expires_at"])
    status = doc["status"]
    ttl_remaining = max(0, int((expires_at - now).total_seconds())) if status == "PENDING" else 0
    return {
        "approval_id": doc["approval_id"],
        "workspace_id": doc["workspace_id"],
        "project_id": doc["project_id"],
        "execution_id": doc["execution_id"],
        "session_id": doc["session_id"],
        "tool_call_id": doc["tool_call_id"],
        "tool_name": doc["tool_name"],
        "args_hash": doc["args_hash"],
        "args_preview": doc.get("args_preview") or {},
        "client_nonce": doc["client_nonce"],
        "risk_level": doc.get("risk_level", "HIGH"),
        "risk_score": float(doc.get("risk_score", 0.0)),
        "reason": doc.get("reason", ""),
        "policy_rules": list(doc.get("policy_rules") or []),
        "status": status,
        "batch_id": doc.get("batch_id"),
        "created_at": _iso_utc(doc["created_at"]),
        "expires_at": _iso_utc(expires_at),
        "ttl_remaining_seconds": ttl_remaining,
        "decided_at": _iso_utc(doc.get("decided_at")),
        "decided_by": doc.get("decided_by"),
        "decided_by_email": doc.get("decided_by_email"),
        "decision_reason": doc.get("decision_reason"),
        "receipt": doc.get("receipt"),
    }


async def _write_audit(db: Any, event_type: str, doc: dict[str, Any], **extra: Any) -> None:
    entry = {
        "event_type": event_type,
        "approval_id": doc["approval_id"],
        "workspace_id": doc["workspace_id"],
        "project_id": doc["project_id"],
        "execution_id": doc["execution_id"],
        "session_id": doc["session_id"],
        "tool_name": doc["tool_name"],
        "args_hash": doc["args_hash"],
        "timestamp": _utc_now(),
        **extra,
    }
    await db.audit_log.insert_one(entry)


async def _emit_count(db: Any, workspace_id: str) -> int:
    now = _utc_now()
    count = await db.approvals.count_documents({
        "workspace_id": workspace_id,
        "status": "PENDING",
        "expires_at": {"$gt": now},
    })
    await emit_workspace_event(
        workspace_id,
        {"type": "approval.count", "workspace_id": workspace_id, "pending": count},
    )
    return int(count)


async def expire_stale_approvals(
    db: Any,
    extra_filter: Optional[dict[str, Any]] = None,
    *,
    now: Optional[datetime] = None,
) -> int:
    """Atomically transition timed-out PENDING approvals to EXPIRED and emit events."""
    now = now or _utc_now()
    query: dict[str, Any] = {
        **(extra_filter or {}),
        "status": "PENDING",
        "expires_at": {"$lte": now},
    }
    cursor = db.approvals.find(query)
    expired_docs: list[dict[str, Any]] = []
    async for candidate in cursor:
        updated = await db.approvals.find_one_and_update(
            {
                "approval_id": candidate["approval_id"],
                "status": "PENDING",
                "expires_at": {"$lte": now},
            },
            {"$set": {"status": "EXPIRED", "decided_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is not None:
            expired_docs.append(updated)

    touched_workspaces: set[str] = set()
    for doc in expired_docs:
        await _write_audit(db, "APPROVAL_EXPIRED", doc)
        await emit_workspace_event(
            doc["workspace_id"],
            {"type": "approval.expired", "approval": serialize_approval(doc, now=now)},
        )
        touched_workspaces.add(doc["workspace_id"])

    for wid in touched_workspaces:
        await _emit_count(db, wid)
    return len(expired_docs)


def _assert_idempotent_binding(existing: dict[str, Any], payload: SDKApprovalCreate) -> None:
    if (
        existing.get("tool_name") != payload.tool_name
        or existing.get("args_hash") != payload.args_hash.lower()
        or existing.get("execution_id") != payload.execution_id
        or existing.get("tool_call_id") != payload.tool_call_id
        or existing.get("client_nonce") != payload.client_nonce
    ):
        raise HTTPException(
            status_code=409,
            detail="Idempotency key conflict: payload action binding does not match existing ticket",
        )


async def create_approval_request(
    db: Any,
    *,
    payload: SDKApprovalCreate,
    sdk_context: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Create or idempotently return a bounded pending HITL approval ticket."""
    project_id = sdk_context["project_id"]
    workspace_id = sdk_context["workspace_id"]
    key_id = sdk_context.get("key_id")
    now = _utc_now()
    norm_hash = payload.args_hash.lower()

    await expire_stale_approvals(db, {"project_id": project_id}, now=now)

    existing = await db.approvals.find_one({
        "idempotency_key": payload.idempotency_key,
        "project_id": project_id,
    })
    if existing is not None:
        _assert_idempotent_binding(existing, payload)
        return serialize_approval(existing, now=now), False

    pending_project = await db.approvals.count_documents({
        "project_id": project_id,
        "status": "PENDING",
        "expires_at": {"$gt": now},
    })
    if pending_project >= MAX_PENDING_PER_PROJECT:
        raise HTTPException(
            status_code=429,
            detail=f"Project pending approval queue limit ({MAX_PENDING_PER_PROJECT}) reached",
        )

    pending_session = await db.approvals.count_documents({
        "project_id": project_id,
        "session_id": payload.session_id,
        "status": "PENDING",
        "expires_at": {"$gt": now},
    })
    if pending_session >= MAX_PENDING_PER_SESSION:
        raise HTTPException(
            status_code=429,
            detail=f"Session pending approval queue limit ({MAX_PENDING_PER_SESSION}) reached",
        )

    ttl_seconds = min(max(int(payload.ttl_seconds or DEFAULT_APPROVAL_TTL_SECONDS), 1), MAX_APPROVAL_TTL_SECONDS)
    approval_id = f"apr_{uuid.uuid4().hex}"
    doc = {
        "_id": approval_id,
        "approval_id": approval_id,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "key_id": key_id,
        "execution_id": payload.execution_id,
        "session_id": payload.session_id,
        "tool_call_id": payload.tool_call_id,
        "tool_name": payload.tool_name,
        "args_hash": norm_hash,
        "args_preview": redact_args_preview(payload.args_preview),
        "client_nonce": payload.client_nonce,
        "idempotency_key": payload.idempotency_key,
        "risk_level": str(payload.risk_level or "HIGH").upper(),
        "risk_score": float(payload.risk_score),
        "reason": str(payload.reason or ""),
        "policy_rules": list(payload.policy_rules or []),
        "batch_id": payload.batch_id,
        "status": "PENDING",
        "created_at": now,
        "expires_at": now + timedelta(seconds=ttl_seconds),
        "decided_at": None,
        "decided_by": None,
        "decided_by_email": None,
        "decision_reason": None,
        "decision_idempotency_key": None,
        "receipt": None,
    }

    try:
        await db.approvals.insert_one(doc)
    except DuplicateKeyError:
        winner = await db.approvals.find_one({
            "idempotency_key": payload.idempotency_key,
            "project_id": project_id,
        })
        if winner is None:
            raise HTTPException(status_code=409, detail="Concurrent approval creation conflict")
        _assert_idempotent_binding(winner, payload)
        return serialize_approval(winner, now=now), False

    await _write_audit(db, "APPROVAL_CREATED", doc, key_id=key_id)
    serialized = serialize_approval(doc, now=now)
    await emit_workspace_event(workspace_id, {"type": "approval.created", "approval": serialized})
    await _emit_count(db, workspace_id)
    return serialized, True


async def _refresh_single_expiry(db: Any, doc: dict[str, Any], *, now: Optional[datetime] = None) -> dict[str, Any]:
    now = now or _utc_now()
    if doc["status"] == "PENDING" and _as_utc(doc["expires_at"]) <= now:
        expired = await db.approvals.find_one_and_update(
            {"approval_id": doc["approval_id"], "status": "PENDING", "expires_at": {"$lte": now}},
            {"$set": {"status": "EXPIRED", "decided_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if expired is not None:
            await _write_audit(db, "APPROVAL_EXPIRED", expired)
            await emit_workspace_event(
                expired["workspace_id"],
                {"type": "approval.expired", "approval": serialize_approval(expired, now=now)},
            )
            await _emit_count(db, expired["workspace_id"])
            return expired
        refetched = await db.approvals.find_one({"approval_id": doc["approval_id"]})
        if refetched is not None:
            return refetched
    return doc


async def get_approval_for_sdk(
    db: Any,
    *,
    approval_id: str,
    sdk_context: dict[str, Any],
) -> dict[str, Any]:
    """Fetch a single approval record for SDK polling, lazily marking expiry."""
    doc = await db.approvals.find_one({"approval_id": approval_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Approval request not found")
    if doc["project_id"] != sdk_context["project_id"]:
        raise HTTPException(status_code=403, detail="Not authorized to access this approval request")
    doc = await _refresh_single_expiry(db, doc)
    return serialize_approval(doc)


async def get_approval_for_user(
    db: Any,
    *,
    approval_id: str,
    user: dict[str, Any],
) -> dict[str, Any]:
    """Fetch a single approval record for an authenticated dashboard user."""
    doc = await db.approvals.find_one({"approval_id": approval_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Approval request not found")
    await verify_workspace_access(db, doc["workspace_id"], user, require_approver=False)
    doc = await _refresh_single_expiry(db, doc)
    return serialize_approval(doc)


async def list_approvals(
    db: Any,
    *,
    user: dict[str, Any],
    workspace_id: Optional[str] = None,
    project_id: Optional[str] = None,
    status_filter: Optional[str] = None,
    risk_level: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    """List approval tickets scoped to authorized workspaces/projects."""
    now = _utc_now()
    if workspace_id:
        await verify_workspace_access(db, workspace_id, user, require_approver=False)
        workspace_ids = [workspace_id]
    else:
        workspace_ids = await list_accessible_workspace_ids(db, user)

    if not workspace_ids:
        return {"data": [], "meta": {"total": 0, "page": page, "limit": limit, "has_next": False}}

    await expire_stale_approvals(db, {"workspace_id": {"$in": workspace_ids}}, now=now)

    query: dict[str, Any] = {"workspace_id": {"$in": workspace_ids}}
    if project_id:
        query["project_id"] = project_id
    if status_filter:
        norm_status = status_filter.strip().upper()
        if norm_status == "HISTORY":
            query["status"] = {"$in": ["APPROVED", "DENIED", "EXPIRED", "CANCELLED"]}
        elif norm_status != "ALL":
            query["status"] = norm_status
    if risk_level:
        query["risk_level"] = risk_level.strip().upper()
    if search and search.strip():
        escaped = re.escape(search.strip())
        query["$or"] = [
            {"tool_name": {"$regex": escaped, "$options": "i"}},
            {"execution_id": {"$regex": escaped, "$options": "i"}},
            {"reason": {"$regex": escaped, "$options": "i"}},
            {"approval_id": {"$regex": escaped, "$options": "i"}},
        ]

    skip = (page - 1) * limit
    total = await db.approvals.count_documents(query)
    sort_dir = 1 if query.get("status") == "PENDING" else -1
    sort_field = "expires_at" if query.get("status") == "PENDING" else "created_at"
    cursor = db.approvals.find(query).sort(sort_field, sort_dir).skip(skip).limit(limit)

    items = [serialize_approval(doc, now=now) async for doc in cursor]
    return {
        "data": items,
        "meta": {
            "total": total,
            "page": page,
            "limit": limit,
            "has_next": (skip + limit) < total,
        },
    }


async def get_pending_count(
    db: Any,
    *,
    user: dict[str, Any],
    workspace_id: Optional[str] = None,
    project_id: Optional[str] = None,
) -> dict[str, Any]:
    """Return active non-expired pending approval count for accessible workspaces."""
    now = _utc_now()
    if workspace_id:
        await verify_workspace_access(db, workspace_id, user, require_approver=False)
        workspace_ids = [workspace_id]
    else:
        workspace_ids = await list_accessible_workspace_ids(db, user)

    if not workspace_ids:
        return {"pending": 0, "workspace_id": workspace_id}

    await expire_stale_approvals(db, {"workspace_id": {"$in": workspace_ids}}, now=now)

    query: dict[str, Any] = {
        "workspace_id": {"$in": workspace_ids},
        "status": "PENDING",
        "expires_at": {"$gt": now},
    }
    if project_id:
        query["project_id"] = project_id
    pending = await db.approvals.count_documents(query)
    return {"pending": int(pending), "workspace_id": workspace_id}


async def decide_approval(
    db: Any,
    *,
    approval_id: str,
    decision_in: ApprovalDecisionRequest,
    user: dict[str, Any],
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Atomically transition PENDING -> APPROVED | DENIED and mint signed receipt."""
    try:
        target_status = ApprovalDecisionRequest.normalize_decision(decision_in.decision)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    doc = await db.approvals.find_one({"approval_id": approval_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Approval request not found")

    await verify_workspace_access(db, doc["workspace_id"], user, require_approver=True)

    now = _utc_now()
    if (
        idempotency_key
        and doc.get("decision_idempotency_key") == idempotency_key
        and doc.get("decided_by") == user["user_id"]
        and doc.get("status") == target_status
    ):
        return serialize_approval(doc, now=now)

    set_fields: dict[str, Any] = {
        "status": target_status,
        "decided_at": now,
        "decided_by": user["user_id"],
        "decided_by_email": user.get("email"),
        "decision_reason": decision_in.reason,
        "decision_idempotency_key": idempotency_key,
    }
    if target_status == "APPROVED":
        set_fields["receipt"] = _build_receipt(doc, user, now)

    updated = await db.approvals.find_one_and_update(
        {
            "approval_id": approval_id,
            "status": "PENDING",
            "expires_at": {"$gt": now},
        },
        {"$set": set_fields},
        return_document=ReturnDocument.AFTER,
    )

    if updated is None:
        current = await db.approvals.find_one({"approval_id": approval_id})
        if current is None:
            raise HTTPException(status_code=404, detail="Approval request not found")
        if current["status"] == "PENDING" and _as_utc(current["expires_at"]) <= now:
            await _refresh_single_expiry(db, current, now=now)
            raise HTTPException(status_code=410, detail="Approval request has expired")
        if current["status"] == "EXPIRED":
            raise HTTPException(status_code=410, detail="Approval request has expired")
        if (
            idempotency_key
            and current.get("decision_idempotency_key") == idempotency_key
            and current.get("decided_by") == user["user_id"]
            and current.get("status") == target_status
        ):
            return serialize_approval(current, now=now)
        raise HTTPException(
            status_code=409,
            detail=f"Approval request already transitioned to {current['status']}",
        )

    event_type = "APPROVAL_APPROVED" if target_status == "APPROVED" else "APPROVAL_DENIED"
    await _write_audit(
        db,
        event_type,
        updated,
        performed_by=user["user_id"],
        decision_reason=decision_in.reason,
    )
    serialized = serialize_approval(updated, now=now)
    await emit_workspace_event(
        updated["workspace_id"],
        {"type": "approval.updated", "approval": serialized},
    )
    await _emit_count(db, updated["workspace_id"])
    return serialized


async def cancel_approval(
    db: Any,
    *,
    approval_id: str,
    sdk_context: dict[str, Any],
    reason: Optional[str] = None,
) -> dict[str, Any]:
    """Cancel a pending approval ticket from the owning SDK project."""
    doc = await db.approvals.find_one({"approval_id": approval_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Approval request not found")
    if doc["project_id"] != sdk_context["project_id"]:
        raise HTTPException(status_code=403, detail="Not authorized to cancel this approval request")

    now = _utc_now()
    if doc["status"] == "CANCELLED":
        return serialize_approval(doc, now=now)
    if doc["status"] == "EXPIRED" or (doc["status"] == "PENDING" and _as_utc(doc["expires_at"]) <= now):
        await _refresh_single_expiry(db, doc, now=now)
        raise HTTPException(status_code=410, detail="Approval request already expired")

    updated = await db.approvals.find_one_and_update(
        {
            "approval_id": approval_id,
            "status": "PENDING",
            "expires_at": {"$gt": now},
        },
        {
            "$set": {
                "status": "CANCELLED",
                "decided_at": now,
                "decision_reason": reason or "Cancelled by SDK",
            }
        },
        return_document=ReturnDocument.AFTER,
    )

    if updated is None:
        current = await db.approvals.find_one({"approval_id": approval_id})
        if current is None:
            raise HTTPException(status_code=404, detail="Approval request not found")
        if current["status"] == "CANCELLED":
            return serialize_approval(current, now=now)
        if current["status"] == "EXPIRED":
            raise HTTPException(status_code=410, detail="Approval request already expired")
        raise HTTPException(
            status_code=409,
            detail=f"Cannot cancel approval in terminal status {current['status']}",
        )

    await _write_audit(db, "APPROVAL_CANCELLED", updated, reason=reason or "Cancelled by SDK")
    serialized = serialize_approval(updated, now=now)
    await emit_workspace_event(
        updated["workspace_id"],
        {"type": "approval.updated", "approval": serialized},
    )
    await _emit_count(db, updated["workspace_id"])
    return serialized


async def cancel_session_approvals(
    db: Any,
    *,
    project_id: str,
    execution_id: Optional[str] = None,
    session_id: Optional[str] = None,
    reason: str = "Session cancelled",
) -> int:
    """Cancel all remaining PENDING approvals matching an execution or session."""
    if not execution_id and not session_id:
        return 0
    now = _utc_now()
    query: dict[str, Any] = {"project_id": project_id, "status": "PENDING"}
    if execution_id:
        query["execution_id"] = execution_id
    elif session_id:
        query["session_id"] = session_id

    cursor = db.approvals.find(query)
    cancelled: list[dict[str, Any]] = []
    async for doc in cursor:
        updated = await db.approvals.find_one_and_update(
            {"approval_id": doc["approval_id"], "status": "PENDING"},
            {"$set": {"status": "CANCELLED", "decided_at": now, "decision_reason": reason}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is not None:
            cancelled.append(updated)

    touched_workspaces: set[str] = set()
    for doc in cancelled:
        await _write_audit(db, "APPROVAL_CANCELLED", doc, reason=reason)
        await emit_workspace_event(
            doc["workspace_id"],
            {"type": "approval.updated", "approval": serialize_approval(doc, now=now)},
        )
        touched_workspaces.add(doc["workspace_id"])

    for wid in touched_workspaces:
        await _emit_count(db, wid)
    return len(cancelled)
