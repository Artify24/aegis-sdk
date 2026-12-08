"""Workspace and project authorization helpers for HTTP and WebSocket routes."""

from __future__ import annotations

from typing import Any, Optional
import jwt
from fastapi import HTTPException

from app.config import settings
from app.services.redis_service import is_access_jti_revoked, is_token_revoked_for_user

OWNER_ROLES = frozenset({"owner"})
ADMIN_ROLES = frozenset({"owner", "admin"})
APPROVER_ROLES = frozenset({"owner", "admin", "approver"})
WRITER_ROLES = frozenset({"owner", "admin", "approver", "member"})
READER_ROLES = frozenset({"owner", "admin", "approver", "member", "viewer"})


async def resolve_user_from_token(db: Any, token: str) -> Optional[dict]:
    """Decode dashboard access JWT token and load active user record."""
    if not token:
        return None
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None

    # Enforce strict access-token-only usage on dashboard endpoints/sockets.
    if payload.get("type") != "access":
        return None
    jti = payload.get("jti")
    if jti and await is_access_jti_revoked(str(jti)):
        return None
    if await is_token_revoked_for_user(payload.get("user_id"), payload.get("iat")):
        return None

    user_id = payload.get("user_id")
    email = payload.get("sub")
    user = None
    if user_id:
        user = await db.users.find_one({"user_id": user_id})
    if user is None and email:
        user = await db.users.find_one({"email": email})
    if not user or not user.get("is_active", True):
        return None
    return user


async def get_workspace_role(db: Any, workspace_id: str, user: dict) -> Optional[str]:
    """Return user's active role in *workspace_id*, or None if unauthorized/missing."""
    ws = await db.workspaces.find_one({"workspace_id": workspace_id, "is_active": True})
    if not ws:
        return None
    user_id = user.get("user_id")
    if ws.get("owner_id") == user_id:
        return "owner"
    member = await db.workspace_members.find_one({
        "workspace_id": workspace_id,
        "user_id": user_id,
    })
    if not member or not member.get("is_active", True):
        return None
    role = str(member.get("role") or "member").strip().lower()
    return role


async def verify_workspace_access(
    db: Any,
    workspace_id: str,
    user: dict,
    *,
    require_approver: bool = False,
    allowed_roles: Optional[frozenset[str]] = None,
) -> dict:
    """Ensure workspace exists and *user* has sufficient access; returns workspace + role."""
    ws = await db.workspaces.find_one({"workspace_id": workspace_id, "is_active": True})
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")

    role = await get_workspace_role(db, workspace_id, user)
    if role is None:
        raise HTTPException(status_code=403, detail="Not authorized to access this workspace")
    required = APPROVER_ROLES if require_approver else (allowed_roles or READER_ROLES)
    if role not in required:
        raise HTTPException(
            status_code=403,
            detail=(
                "Approver permissions (owner/admin/approver) required"
                if require_approver
                else f"Insufficient workspace permissions (role '{role}' not permitted)"
            ),
        )
    return {"workspace": ws, "role": role}


async def verify_project_access(
    db: Any,
    project_id: str,
    user: dict,
    *,
    require_approver: bool = False,
    allowed_roles: Optional[frozenset[str]] = None,
) -> dict:
    """Ensure project exists and user has access via workspace membership or project ownership."""
    project = await db.projects.find_one({"_id": project_id, "is_active": True})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    user_id = user.get("user_id")
    ws_id = project.get("workspace_id")
    role = await get_workspace_role(db, ws_id, user) if ws_id else None
    if role is None and not ws_id and project.get("owner_id") == user_id:
        role = "owner"

    if role is None:
        raise HTTPException(status_code=403, detail="Not authorized to access this project")
    required = APPROVER_ROLES if require_approver else (allowed_roles or READER_ROLES)
    if role not in required:
        raise HTTPException(
            status_code=403,
            detail=(
                "Approver permissions (owner/admin/approver) required"
                if require_approver
                else f"Insufficient project permissions (role '{role}' not permitted)"
            ),
        )
    return {"project": project, "role": role}


async def list_accessible_workspace_ids(db: Any, user: dict) -> list[str]:
    """Return all active workspace IDs accessible to *user*."""
    user_id = user.get("user_id")
    ids: list[str] = []

    cursor_owned = db.workspaces.find({"owner_id": user_id, "is_active": True})
    async for ws in cursor_owned:
        wid = ws.get("workspace_id")
        if wid and wid not in ids:
            ids.append(wid)

    cursor_members = db.workspace_members.find({"user_id": user_id})
    member_wids: list[str] = []
    async for mem in cursor_members:
        if mem.get("is_active", True) and mem.get("workspace_id"):
            member_wids.append(mem["workspace_id"])

    if member_wids:
        cursor_ws = db.workspaces.find({"workspace_id": {"$in": member_wids}, "is_active": True})
        async for ws in cursor_ws:
            wid = ws.get("workspace_id")
            if wid and wid not in ids:
                ids.append(wid)

    return ids
