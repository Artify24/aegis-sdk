"""Enterprise SSO routes (OIDC PKCE + domain-scoped provider configuration)."""

from __future__ import annotations

from datetime import datetime, timezone
import os
import re
from typing import Literal, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.config import settings
from app.database import get_database
from app.middleware.rate_limit import limiter
from app.routers.auth import _issue_session_response
from app.services.access_service import ADMIN_ROLES, verify_workspace_access
from app.services.auth_service import get_current_user
from app.services.sso_service import (
    create_oidc_login_redirect,
    encrypt_sso_client_secret,
    serialize_sso_config,
    verify_oidc_callback,
)

router = APIRouter(prefix="/api/auth/sso", tags=["sso"])


class SSOConfigCreate(BaseModel):
    workspace_id: str
    domain: str
    protocol: Literal["oidc", "saml"] = "oidc"
    issuer: str
    client_id: str
    client_secret: str
    jit_default_role: Literal["member", "viewer", "approver", "admin"] = "member"
    enforced: bool = False


@router.get("/configs")
async def list_sso_configs(workspace_id: str, user: dict = Depends(get_current_user)):
    db = get_database()
    await verify_workspace_access(db, workspace_id, user, allowed_roles=ADMIN_ROLES)
    out = []
    async for doc in db.sso_configs.find({"workspace_id": workspace_id}):
        out.append(serialize_sso_config(doc))
    return out


@router.post("/configs", status_code=status.HTTP_201_CREATED)
async def upsert_sso_config(body: SSOConfigCreate, user: dict = Depends(get_current_user)):
    db = get_database()
    await verify_workspace_access(db, body.workspace_id, user, allowed_roles=ADMIN_ROLES)
    norm_domain = body.domain.strip().lower()
    if not norm_domain or "." not in norm_domain:
        raise HTTPException(status_code=400, detail="Valid corporate domain is required")

    existing = await db.sso_configs.find_one({"domain": norm_domain})
    if existing and existing.get("workspace_id") != body.workspace_id:
        raise HTTPException(status_code=409, detail="Domain is already bound to another workspace")

    doc = {
        "workspace_id": body.workspace_id,
        "domain": norm_domain,
        "protocol": body.protocol,
        "issuer": body.issuer.strip(),
        "client_id": body.client_id.strip(),
        "client_secret_encrypted": encrypt_sso_client_secret(body.client_secret),
        "jit_default_role": body.jit_default_role,
        "enforced": bool(body.enforced),
        "is_active": True,
        "created_at": datetime.now(timezone.utc),
        "updated_by": user["user_id"],
    }
    if existing:
        await db.sso_configs.update_one({"domain": norm_domain}, {"$set": doc})
    else:
        await db.sso_configs.insert_one(doc)
    return serialize_sso_config(doc)


@router.delete("/configs/{domain}")
async def delete_sso_config(domain: str, workspace_id: str, user: dict = Depends(get_current_user)):
    db = get_database()
    await verify_workspace_access(db, workspace_id, user, allowed_roles=ADMIN_ROLES)
    norm_domain = domain.strip().lower()
    res = await db.sso_configs.delete_one({"domain": norm_domain, "workspace_id": workspace_id})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="SSO config not found")
    return {"deleted": True, "domain": norm_domain}


@router.get("/oidc/login")
@limiter.limit("30/minute")
async def oidc_login(
    request: Request,
    domain: str,
    redirect_uri: Optional[str] = Query(default=None),
    redirect: bool = Query(default=False),
):
    db = get_database()
    cb_uri = redirect_uri or str(request.url_for("oidc_callback"))
    auth_url = await create_oidc_login_redirect(db, domain=domain, redirect_uri=cb_uri)
    if redirect:
        return RedirectResponse(url=auth_url, status_code=302)
    return {"authorization_url": auth_url}


@router.get("/oidc/callback", name="oidc_callback")
@limiter.limit("30/minute")
async def oidc_callback(
    request: Request,
    response: Response,
    code: str,
    state: str,
    mode: str = Query(default="json"),
):
    db = get_database()
    identity = await verify_oidc_callback(db, code=code, state=state)
    now = datetime.now(timezone.utc)
    email = identity["email"]
    user = await db.users.find_one({"email": email})

    if not user:
        base_uname = re.sub(r"[^a-zA-Z0-9_.-]+", "_", identity["name"]).strip("_") or "sso_user"
        uname = base_uname
        suffix = 1
        while await db.users.find_one({"username": uname}):
            uname = f"{base_uname}_{suffix}"
            suffix += 1
        user = {
            "user_id": str(uuid.uuid4()),
            "username": uname,
            "email": email,
            "hashed_password": "",
            "created_at": now,
            "is_active": True,
            "is_verified": True,
            "mfa_enabled": False,
            "plan": "enterprise",
            "sso_domain": identity["domain"],
        }
        await db.users.insert_one(user)
    elif not user.get("is_active", True):
        raise HTTPException(status_code=403, detail="Account is inactive")
    elif not user.get("is_verified", False):
        await db.users.update_one(
            {"user_id": user["user_id"]},
            {"$set": {"is_verified": True, "verified_at": now}},
        )
        user["is_verified"] = True

    ws = await db.workspaces.find_one({"workspace_id": identity["workspace_id"], "is_active": True})
    if ws and ws.get("owner_id") != user["user_id"]:
        member = await db.workspace_members.find_one({
            "workspace_id": identity["workspace_id"],
            "user_id": user["user_id"],
        })
        if not member:
            await db.workspace_members.insert_one({
                "workspace_id": identity["workspace_id"],
                "user_id": user["user_id"],
                "role": identity["jit_default_role"],
                "is_active": True,
                "created_at": now,
                "provisioned_by": "oidc_jit",
            })

    payload = _issue_session_response(request, response, user)
    if mode == "redirect":
        fe_url = (os.environ.get("FRONTEND_URL") or getattr(settings, "FRONTEND_URL", "http://localhost:3000")).rstrip("/")
        redir = RedirectResponse(url=f"{fe_url}/dashboard", status_code=302)
        for k, v in response.raw_headers:
            if k.lower() == b"set-cookie":
                redir.raw_headers.append((k, v))
        return redir
    return payload
