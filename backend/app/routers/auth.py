from datetime import datetime, timedelta, timezone
import hashlib
import logging
import os
import re
import secrets
from typing import Any, Literal, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
import jwt
from pydantic import BaseModel, EmailStr, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.config import settings
from app.database import get_database
from app.middleware.rate_limit import limiter
from app.models import UserLogin, UserRegister, UserResponse
from app.services.access_service import get_workspace_role, verify_project_access
from app.services.auth_service import (
    REFRESH_COOKIE_NAME,
    clear_auth_cookies,
    create_access_token,
    create_refresh_token,
    ensure_csrf_header,
    extract_access_token,
    get_current_user,
    get_current_user_email,
    get_password_hash,
    set_auth_cookies,
    verify_password,
)
from app.services.email_service import get_email_sender
from app.services.redis_service import (
    is_refresh_family_revoked,
    is_token_revoked_for_user,
    mark_refresh_jti_used,
    revoke_access_jti,
    revoke_refresh_family,
    revoke_user_tokens_before,
    store_ws_ticket,
)
from app.services.sso_service import extract_email_domain
from app.services.totp_service import (
    build_otpauth_uri,
    decrypt_secret,
    encrypt_secret,
    generate_recovery_codes,
    generate_totp_secret,
    hash_recovery_code,
    verify_totp_code,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth", tags=["auth"])


class WsTicketRequest(BaseModel):
    scope: Literal["workspace", "project"]
    resource_id: str


class VerifyEmailRequest(BaseModel):
    token: str


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str = Field(min_length=8)


class MFAVerifyRequest(BaseModel):
    code: str


class MFADisableRequest(BaseModel):
    password: str
    code: str


class MFAChallengeRequest(BaseModel):
    challenge_token: str
    code: str


def _hash_email_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _require_verified_email() -> bool:
    raw = os.environ.get("REQUIRE_VERIFIED_EMAIL")
    if raw is not None:
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(getattr(settings, "REQUIRE_VERIFIED_EMAIL", False))


def _frontend_base_url() -> str:
    return (os.environ.get("FRONTEND_URL") or getattr(settings, "FRONTEND_URL", "http://localhost:3000")).rstrip("/")


async def _dispatch_verification_email(db: Any, user_doc: dict[str, Any]) -> None:
    raw_token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    await db.email_tokens.insert_one({
        "token_hash": _hash_email_token(raw_token),
        "user_id": user_doc["user_id"],
        "email": user_doc["email"],
        "purpose": "verify_email",
        "created_at": now,
        "expires_at": now + timedelta(hours=24),
        "consumed_at": None,
    })
    link = f"{_frontend_base_url()}/verify-email?token={raw_token}"
    sender = get_email_sender()
    await sender.send(
        to=user_doc["email"],
        subject="Verify your Aegis Cloud email",
        text_body=f"Verify your email address by visiting:\n\n{link}\n\nThis link expires in 24 hours.",
    )


def _issue_session_response(
    request: Request,
    response: Response,
    user: dict[str, Any],
) -> dict[str, Any]:
    user_id = user.get("user_id", "")
    family_id = str(uuid.uuid4())
    access_token = create_access_token(
        data={"sub": user["email"], "user_id": user_id, "type": "access"}
    )
    refresh_token = create_refresh_token(
        data={"sub": user["email"], "user_id": user_id},
        expires_delta=timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        family_id=family_id,
    )
    set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=refresh_token,
    )
    user_payload = {
        "user_id": user_id,
        "username": user["username"],
        "email": user["email"],
        "is_verified": bool(user.get("is_verified", False)),
        "mfa_enabled": bool(user.get("mfa_enabled", False)),
    }
    if request.headers.get("X-Auth-Transport", "").strip().lower() == "cookie":
        return {"token_type": "cookie", "user": user_payload}
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user": user_payload,
    }


def _create_mfa_challenge_token(user: dict[str, Any]) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": user["email"],
            "user_id": user["user_id"],
            "type": "mfa_challenge",
            "jti": str(uuid.uuid4()),
            "iat": int(now.timestamp()),
            "exp": now + timedelta(minutes=5),
        },
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )


@router.post("/register", response_model=UserResponse)
@limiter.limit("20/minute")
async def register(request: Request, user_in: UserRegister):
    db = get_database()

    existing_user = await db.users.find_one({
        "$or": [
            {"email": user_in.email},
            {"username": user_in.username},
        ]
    })
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username or email already registered",
        )

    hashed_password = get_password_hash(user_in.password)
    user_doc = {
        "user_id": str(uuid.uuid4()),
        "username": user_in.username,
        "email": user_in.email,
        "hashed_password": hashed_password,
        "created_at": datetime.now(timezone.utc),
        "is_active": True,
        "is_verified": False,
        "mfa_enabled": False,
        "plan": "free",
    }

    try:
        await db.users.insert_one(user_doc)
    except DuplicateKeyError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username or email already registered",
        )

    base_slug = re.sub(r"[^a-z0-9]+", "-", f"{user_in.username}-workspace".lower()).strip("-") or "workspace"
    slug = base_slug
    counter = 1
    while await db.workspaces.find_one({"slug": slug}):
        slug = f"{base_slug}-{counter}"
        counter += 1

    workspace_doc = {
        "workspace_id": str(uuid.uuid4()),
        "owner_id": user_doc["user_id"],
        "name": f"{user_in.username}'s Workspace",
        "slug": slug,
        "plan": "free",
        "created_at": datetime.now(timezone.utc),
        "is_active": True,
    }
    try:
        await db.workspaces.insert_one(workspace_doc)
    except DuplicateKeyError:
        workspace_doc["slug"] = f"{base_slug}-{uuid.uuid4().hex[:6]}"
        await db.workspaces.insert_one(workspace_doc)

    try:
        await _dispatch_verification_email(db, user_doc)
    except Exception:
        logger.warning("Failed to dispatch verification email for %s", user_doc["email"], exc_info=True)

    return UserResponse(
        user_id=user_doc["user_id"],
        username=user_in.username,
        email=user_in.email,
        created_at=user_doc["created_at"],
        is_active=user_doc["is_active"],
        is_verified=user_doc["is_verified"],
        plan=user_doc["plan"],
        mfa_enabled=False,
    )


@router.post("/verify-email")
@limiter.limit("20/minute")
async def verify_email(request: Request, body: VerifyEmailRequest):
    db = get_database()
    now = datetime.now(timezone.utc)
    tok_hash = _hash_email_token(body.token)
    doc = await db.email_tokens.find_one_and_update(
        {
            "token_hash": tok_hash,
            "purpose": "verify_email",
            "consumed_at": None,
        },
        {"$set": {"consumed_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not doc or _as_utc(doc["expires_at"]) <= now:
        raise HTTPException(status_code=400, detail="Verification token is invalid or expired")

    await db.users.update_one(
        {"user_id": doc["user_id"]},
        {"$set": {"is_verified": True, "verified_at": now}},
    )
    return {"verified": True, "email": doc["email"]}


@router.post("/resend-verification", status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("5/minute")
async def resend_verification(request: Request, body: ResendVerificationRequest):
    db = get_database()
    user = await db.users.find_one({"email": body.email})
    if user and user.get("is_active", True) and not user.get("is_verified", False):
        try:
            await _dispatch_verification_email(db, user)
        except Exception:
            logger.warning("Failed resending verification email", exc_info=True)
    return {"message": "If an unverified account exists for that email, a verification link has been sent."}


@router.post("/forgot-password", status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("10/minute")
async def forgot_password(request: Request, body: ForgotPasswordRequest):
    db = get_database()
    user = await db.users.find_one({"email": body.email})
    if user and user.get("is_active", True):
        raw_token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        await db.email_tokens.insert_one({
            "token_hash": _hash_email_token(raw_token),
            "user_id": user["user_id"],
            "email": user["email"],
            "purpose": "reset_password",
            "created_at": now,
            "expires_at": now + timedelta(minutes=15),
            "consumed_at": None,
        })
        link = f"{_frontend_base_url()}/reset-password?token={raw_token}"
        try:
            sender = get_email_sender()
            await sender.send(
                to=user["email"],
                subject="Reset your Aegis Cloud password",
                text_body=f"Reset your password using the link below (valid for 15 minutes):\n\n{link}",
            )
        except Exception:
            logger.warning("Failed sending password reset email", exc_info=True)
    return {"message": "If an account exists for that email, a password reset link has been sent."}


@router.post("/reset-password")
@limiter.limit("10/minute")
async def reset_password(request: Request, body: ResetPasswordRequest):
    db = get_database()
    now = datetime.now(timezone.utc)
    tok_hash = _hash_email_token(body.token)
    doc = await db.email_tokens.find_one_and_update(
        {
            "token_hash": tok_hash,
            "purpose": "reset_password",
            "consumed_at": None,
        },
        {"$set": {"consumed_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not doc or _as_utc(doc["expires_at"]) <= now:
        raise HTTPException(status_code=400, detail="Password reset token is invalid or expired")

    new_hash = get_password_hash(body.new_password)
    await db.users.update_one(
        {"user_id": doc["user_id"]},
        {"$set": {"hashed_password": new_hash, "password_changed_at": now}},
    )
    # Revoke all existing sessions / refresh tokens issued prior to the password reset.
    await revoke_user_tokens_before(str(doc["user_id"]), cutoff_ts=now.timestamp() + 1.0)
    return {"message": "Password updated successfully. Please sign in again."}


@router.post("/login")
@limiter.limit("30/minute")
async def login(request: Request, response: Response, user_in: UserLogin):
    try:
        db = get_database()
        domain = extract_email_domain(user_in.email)
        if domain:
            sso_cfg = await db.sso_configs.find_one({"domain": domain, "is_active": True})
            if sso_cfg and sso_cfg.get("enforced"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Password login is disabled for this domain; sign in with Enterprise SSO.",
                )

        user = await db.users.find_one({"email": user_in.email})
        if not user or not user.get("hashed_password") or not verify_password(user_in.password, user["hashed_password"]):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not user.get("is_active", True):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is inactive",
            )
        if _require_verified_email() and not user.get("is_verified", False):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Email verification required before signing in",
            )

        if user.get("mfa_enabled"):
            return {
                "mfa_required": True,
                "challenge_token": _create_mfa_challenge_token(user),
            }

        return _issue_session_response(request, response, user)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Authentication error during login")
        raise HTTPException(status_code=500, detail="Authentication service error")


@router.post("/mfa/enroll")
async def mfa_enroll(user: dict = Depends(get_current_user)):
    if user.get("mfa_enabled"):
        raise HTTPException(status_code=400, detail="MFA is already enabled")
    db = get_database()
    secret = generate_totp_secret()
    plain_codes, code_hashes = generate_recovery_codes()
    await db.users.update_one(
        {"user_id": user["user_id"]},
        {
            "$set": {
                "mfa_pending_secret_encrypted": encrypt_secret(secret),
                "mfa_pending_recovery_hashes": code_hashes,
            }
        },
    )
    return {
        "secret": secret,
        "otpauth_uri": build_otpauth_uri(secret=secret, email=user["email"]),
        "recovery_codes": plain_codes,
    }


@router.post("/mfa/verify")
async def mfa_verify_enrollment(body: MFAVerifyRequest, user: dict = Depends(get_current_user)):
    enc = user.get("mfa_pending_secret_encrypted")
    if not enc:
        raise HTTPException(status_code=400, detail="No pending MFA enrollment found")
    secret = decrypt_secret(enc)
    counter = verify_totp_code(secret, body.code)
    if counter is None:
        raise HTTPException(status_code=400, detail="Invalid authenticator code")

    db = get_database()
    await db.users.update_one(
        {"user_id": user["user_id"]},
        {
            "$set": {
                "mfa_enabled": True,
                "mfa_secret_encrypted": enc,
                "mfa_recovery_hashes": list(user.get("mfa_pending_recovery_hashes") or []),
                "mfa_last_counter": counter,
                "mfa_pending_secret_encrypted": None,
                "mfa_pending_recovery_hashes": None,
            }
        },
    )
    return {"mfa_enabled": True}


@router.post("/mfa/disable")
async def mfa_disable(body: MFADisableRequest, user: dict = Depends(get_current_user)):
    if not user.get("mfa_enabled"):
        raise HTTPException(status_code=400, detail="MFA is not enabled")
    if not user.get("hashed_password") or not verify_password(body.password, user["hashed_password"]):
        raise HTTPException(status_code=401, detail="Invalid password")
    enc = user.get("mfa_secret_encrypted")
    secret = decrypt_secret(enc) if enc else ""
    counter = verify_totp_code(
        secret, body.code, last_used_counter=user.get("mfa_last_counter")
    )
    recovery_hashes = list(user.get("mfa_recovery_hashes") or [])
    rec_hash = hash_recovery_code(body.code)
    if counter is None and rec_hash not in recovery_hashes:
        raise HTTPException(status_code=400, detail="Invalid MFA code")

    db = get_database()
    await db.users.update_one(
        {"user_id": user["user_id"]},
        {
            "$set": {
                "mfa_enabled": False,
                "mfa_secret_encrypted": None,
                "mfa_recovery_hashes": [],
                "mfa_last_counter": None,
            }
        },
    )
    return {"mfa_enabled": False}


@router.post("/mfa/challenge")
@limiter.limit("15/minute")
async def mfa_challenge(request: Request, response: Response, body: MFAChallengeRequest):
    try:
        payload = jwt.decode(
            body.challenge_token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
        )
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired MFA challenge")
    if payload.get("type") != "mfa_challenge":
        raise HTTPException(status_code=401, detail="Invalid MFA challenge token type")

    db = get_database()
    user = await db.users.find_one({"user_id": payload.get("user_id")})
    if not user or not user.get("is_active", True) or not user.get("mfa_enabled"):
        raise HTTPException(status_code=401, detail="MFA challenge unavailable")

    enc = user.get("mfa_secret_encrypted")
    secret = decrypt_secret(enc) if enc else ""
    counter = verify_totp_code(
        secret,
        body.code,
        last_used_counter=user.get("mfa_last_counter"),
    )
    if counter is not None:
        await db.users.update_one(
            {"user_id": user["user_id"]},
            {"$set": {"mfa_last_counter": counter}},
        )
        return _issue_session_response(request, response, user)

    recovery_hashes = list(user.get("mfa_recovery_hashes") or [])
    rec_hash = hash_recovery_code(body.code)
    if rec_hash in recovery_hashes:
        recovery_hashes.remove(rec_hash)
        await db.users.update_one(
            {"user_id": user["user_id"]},
            {"$set": {"mfa_recovery_hashes": recovery_hashes}},
        )
        return _issue_session_response(request, response, user)

    raise HTTPException(status_code=401, detail="Invalid MFA verification code")


@router.post("/refresh")
@limiter.limit("30/minute")
async def refresh_token(request: Request, response: Response):
    auth_header = request.headers.get("Authorization")
    token: Optional[str] = None
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1].strip()
    elif request.cookies.get(REFRESH_COOKIE_NAME):
        token = str(request.cookies.get(REFRESH_COOKIE_NAME)).strip()

    if not token:
        raise HTTPException(status_code=401, detail="Refresh token required")

    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
        if payload.get("type") != "refresh":
            raise HTTPException(status_code=401, detail="Invalid token type")

        email = payload.get("sub")
        user_id = payload.get("user_id")
        jti = payload.get("jti")
        family_id = payload.get("family_id")
        if not email or not user_id:
            raise HTTPException(status_code=401, detail="Invalid token payload")

        if await is_token_revoked_for_user(str(user_id), payload.get("iat")):
            clear_auth_cookies(response)
            raise HTTPException(status_code=401, detail="Session revoked")

        ttl_seconds = max(60, int(settings.REFRESH_TOKEN_EXPIRE_DAYS) * 86400)
        if family_id and await is_refresh_family_revoked(str(family_id)):
            clear_auth_cookies(response)
            raise HTTPException(status_code=401, detail="Refresh token family revoked")

        if jti:
            newly_marked = await mark_refresh_jti_used(str(jti), str(family_id or ""), ttl_seconds)
            if not newly_marked:
                if family_id:
                    await revoke_refresh_family(str(family_id), ttl_seconds)
                clear_auth_cookies(response)
                raise HTTPException(status_code=401, detail="Refresh token reuse detected")

        db = get_database()
        user = await db.users.find_one({"user_id": user_id}) or await db.users.find_one({"email": email})
        if not user or not user.get("is_active", True):
            raise HTTPException(status_code=401, detail="User account unavailable")

        new_access_token = create_access_token(
            data={"sub": user["email"], "user_id": user["user_id"], "type": "access"}
        )
        new_refresh_token = create_refresh_token(
            data={"sub": user["email"], "user_id": user["user_id"]},
            expires_delta=timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
            family_id=str(family_id) if family_id else None,
        )
        set_auth_cookies(
            response,
            access_token=new_access_token,
            refresh_token=new_refresh_token,
        )
        if request.headers.get("X-Auth-Transport", "").strip().lower() == "cookie":
            return {"token_type": "cookie"}
        return {
            "access_token": new_access_token,
            "refresh_token": new_refresh_token,
            "token_type": "bearer",
        }
    except jwt.PyJWTError:
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")


@router.post("/logout")
async def logout(request: Request, response: Response):
    auth_header = request.headers.get("Authorization")
    bearer = auth_header.split(" ", 1)[1].strip() if auth_header and auth_header.startswith("Bearer ") else None
    access_tok = extract_access_token(request, bearer)
    refresh_tok = request.cookies.get(REFRESH_COOKIE_NAME)

    now_ts = int(datetime.now(timezone.utc).timestamp())
    if access_tok:
        try:
            payload = jwt.decode(access_tok, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
            jti = payload.get("jti")
            exp = int(payload.get("exp") or (now_ts + 900))
            if jti:
                await revoke_access_jti(str(jti), max(1, exp - now_ts))
        except jwt.PyJWTError:
            pass

    if refresh_tok:
        try:
            r_payload = jwt.decode(refresh_tok, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
            fam = r_payload.get("family_id")
            exp = int(r_payload.get("exp") or (now_ts + 86400))
            if fam:
                await revoke_refresh_family(str(fam), max(60, exp - now_ts))
        except jwt.PyJWTError:
            pass

    clear_auth_cookies(response)
    return {"message": "Successfully logged out"}


@router.post("/ws-ticket")
@limiter.limit("60/minute")
async def issue_ws_ticket(
    request: Request,
    body: WsTicketRequest,
    user: dict = Depends(get_current_user),
):
    """Issue a short-lived, single-use opaque ticket for WebSocket authentication."""
    db = get_database()
    if body.scope == "workspace":
        role = await get_workspace_role(db, body.resource_id, user)
        if role is None:
            raise HTTPException(status_code=403, detail="Not authorized to access this workspace")
    else:
        await verify_project_access(db, body.resource_id, user, require_approver=False)

    ttl = max(5, min(120, int(getattr(settings, "WS_TICKET_TTL_SECONDS", 30))))
    ticket = secrets.token_urlsafe(32)
    await store_ws_ticket(
        ticket,
        {
            "user_id": user.get("user_id"),
            "email": user.get("email"),
            "scope": body.scope,
            "resource_id": body.resource_id,
        },
        ttl_seconds=ttl,
    )
    return {"ticket": ticket, "expires_in": ttl}


@router.get("/me", response_model=UserResponse)
async def get_me(
    request: Request,
    response: Response,
    email: str = Depends(get_current_user_email),
):
    db = get_database()
    user = await db.users.find_one({"email": email})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    ensure_csrf_header(request, response)
    return UserResponse(
        user_id=user.get("user_id", ""),
        username=user["username"],
        email=user["email"],
        created_at=user["created_at"],
        is_active=user.get("is_active", True),
        is_verified=user.get("is_verified", False),
        plan=user.get("plan", "free"),
        mfa_enabled=bool(user.get("mfa_enabled", False)),
    )


@router.get("/verify-token")
async def verify_token(email: str = Depends(get_current_user_email)):
    return {"status": "valid", "email": email}
