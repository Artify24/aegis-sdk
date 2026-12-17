from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from app.middleware.rate_limit import sdk_limiter

from app.config import settings
from app.database import get_database
from app.middleware.sdk_auth_middleware import get_sdk_context
from app.services.api_key_service import hash_api_key
from app.services.approval_service import get_approval_public_keys_payload
from app.services.sdk_auth_service import build_sdk_token

router = APIRouter(prefix="/api/sdk", tags=["sdk"])


def _derive_project_ledger_key(project_id: str) -> str:
    master = (
        os.environ.get("AEGIS_DATA_ENCRYPTION_KEY")
        or getattr(settings, "AEGIS_DATA_ENCRYPTION_KEY", None)
        or settings.JWT_SECRET
    )
    return hmac.new(
        str(master).encode("utf-8"),
        f"aegis-park-ledger:{project_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _compute_policy_hash(policies: list[dict[str, Any]]) -> str:
    """Compute a deterministic SHA256 hash of the policies list for ETag support."""
    # Sort policies by id for deterministic ordering
    sorted_policies = sorted(policies, key=lambda p: p.get("id", ""))
    # Serialize canonically
    canonical = json.dumps(sorted_policies, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    # Return SHA256 hex digest
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _build_bootstrap_payload(db: Any, project: dict[str, Any]) -> dict[str, Any]:
    project_id = project["_id"]
    workspace_id = project["workspace_id"]

    try:
        public_keys = get_approval_public_keys_payload().get("keys", {})
    except Exception:
        public_keys = {}

    policies: list[dict[str, Any]] = []
    cursor = db.policies.find({"workspace_id": workspace_id, "enabled": True})
    async for doc in cursor:
        policies.append({
            "id": str(doc.get("_id") or ""),
            "name": doc.get("name") or "",
            "scope": doc.get("scope") or "global",
            "description": doc.get("description") or "",
        })

    policy_hash = _compute_policy_hash(policies)

    return {
        "approval_public_keys": public_keys,
        "security_override_enabled": bool(project.get("security_override_enabled", True)),
        "park_ledger_key": _derive_project_ledger_key(str(project_id)),
        "policies": policies,
        "policy_hash": policy_hash,
    }


@router.post("/auth")
@sdk_limiter.limit(os.getenv("AEGIS_RATE_LIMIT_SDK_AUTH", "120/minute"))
async def sdk_auth(request: Request):
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        db = get_database()
        await db.audit_log.insert_one({
            "event_type": "SDK_AUTH_FAILED",
            "reason": "Missing or invalid Authorization header",
            "ip_address": request.client.host if request.client else "unknown",
            "timestamp": datetime.now(timezone.utc),
        })
        raise HTTPException(status_code=401, detail="Missing or invalid API key")

    raw_key = auth_header.split(" ", 1)[1].strip().strip('"\'')
    key_hash = hash_api_key(raw_key)

    db = get_database()
    key_doc = await db.api_keys.find_one({"key_hash": key_hash})

    if not key_doc:
        await db.audit_log.insert_one({
            "event_type": "SDK_AUTH_FAILED",
            "reason": "Invalid API key",
            "ip_address": request.client.host if request.client else "unknown",
            "timestamp": datetime.now(timezone.utc),
        })
        raise HTTPException(status_code=401, detail={"error": "INVALID_KEY"})

    if not key_doc.get("is_active", True):
        await db.audit_log.insert_one({
            "event_type": "SDK_AUTH_FAILED",
            "reason": "API key disabled",
            "key_id": key_doc["key_id"],
            "ip_address": request.client.host if request.client else "unknown",
            "timestamp": datetime.now(timezone.utc),
        })
        raise HTTPException(status_code=401, detail={"error": "KEY_DISABLED"})

    if key_doc.get("expires_at") and key_doc["expires_at"] < datetime.now(timezone.utc):
        await db.audit_log.insert_one({
            "event_type": "SDK_AUTH_FAILED",
            "reason": "API key expired",
            "key_id": key_doc["key_id"],
            "ip_address": request.client.host if request.client else "unknown",
            "timestamp": datetime.now(timezone.utc),
        })
        raise HTTPException(status_code=401, detail={"error": "KEY_EXPIRED"})

    project = await db.projects.find_one({"_id": key_doc["project_id"]})
    if not project or not project.get("is_active", True):
        raise HTTPException(status_code=401, detail={"error": "PROJECT_NOT_FOUND_OR_INACTIVE"})

    await db.api_keys.update_one(
        {"key_id": key_doc["key_id"]},
        {"$set": {"last_used_at": datetime.now(timezone.utc)}},
    )

    sdk_token = build_sdk_token(
        project_id=project["_id"],
        workspace_id=project["workspace_id"],
        key_id=key_doc["key_id"],
    )
    bootstrap = await _build_bootstrap_payload(db, project)

    return {
        "sdk_token": sdk_token,
        "project_id": project["_id"],
        "workspace_id": project["workspace_id"],
        "environment": project.get("environment", "development"),
        "sdk_version": project.get("sdk_version", "2.1.2"),
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat(),
        **bootstrap,
    }


@router.get("/bootstrap")
async def sdk_bootstrap(request: Request, response: Response, sdk_context: dict = Depends(get_sdk_context)):
    """Return full zero-config SDK bootstrap settings for an authenticated project.
    
    Supports ETag/If-None-Match for conditional requests (304 Not Modified).
    """
    db = get_database()
    project = await db.projects.find_one({"_id": sdk_context["project_id"], "is_active": True})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found or inactive")
    
    payload = await _build_bootstrap_payload(db, project)
    etag = f'"{payload["policy_hash"]}"'
    
    # Check If-None-Match header for conditional request
    if_none_match = request.headers.get("if-none-match")
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag})
    
    # Set ETag header and return full payload
    response.headers["ETag"] = etag
    return {
        "project_id": project["_id"],
        "workspace_id": project["workspace_id"],
        "environment": project.get("environment", "development"),
        **payload,
    }
