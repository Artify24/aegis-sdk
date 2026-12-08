from datetime import datetime, timedelta, timezone
import os
import secrets
from typing import Optional
import uuid

import bcrypt
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordBearer
import jwt

from ..config import settings
from .redis_service import is_access_jti_revoked, is_token_revoked_for_user

ACCESS_COOKIE_NAME = "aegis_access_token"
REFRESH_COOKIE_NAME = "aegis_refresh_token"
CSRF_COOKIE_NAME = "aegis_csrf_token"

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)


def _is_prod_env() -> bool:
    env_name = str(
        os.environ.get("ENVIRONMENT")
        or os.environ.get("AEGIS_ENV")
        or getattr(settings, "ENVIRONMENT", "development")
    ).strip().lower()
    return env_name in ("production", "prod")


def cookie_secure_flag() -> bool:
    if settings.COOKIE_SECURE is not None:
        return bool(settings.COOKIE_SECURE)
    return _is_prod_env()


def cookie_samesite() -> str:
    raw = str(getattr(settings, "COOKIE_SAMESITE", "lax") or "lax").strip().lower()
    return raw if raw in ("lax", "strict", "none") else "lax"


def set_auth_cookies(
    response: Response,
    *,
    access_token: str,
    refresh_token: Optional[str] = None,
    csrf_token: Optional[str] = None,
) -> str:
    """Attach HttpOnly access/refresh cookies and readable double-submit CSRF cookie."""
    secure = cookie_secure_flag()
    samesite = cookie_samesite()
    domain = getattr(settings, "COOKIE_DOMAIN", None) or None

    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=secure,
        samesite=samesite,
        max_age=int(settings.ACCESS_TOKEN_EXPIRE_MINUTES) * 60,
        path="/api",
        domain=domain,
    )
    if refresh_token is not None:
        response.set_cookie(
            key=REFRESH_COOKIE_NAME,
            value=refresh_token,
            httponly=True,
            secure=secure,
            samesite=samesite,
            max_age=int(settings.REFRESH_TOKEN_EXPIRE_DAYS) * 86400,
            path="/api/auth",
            domain=domain,
        )
    csrf_val = csrf_token or secrets.token_urlsafe(32)
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_val,
        httponly=False,
        secure=secure,
        samesite=samesite,
        max_age=int(settings.REFRESH_TOKEN_EXPIRE_DAYS) * 86400,
        path="/",
        domain=domain,
    )
    response.headers["X-CSRF-Token"] = csrf_val
    return csrf_val


def ensure_csrf_header(request: Request, response: Response) -> Optional[str]:
    """Mirror/mint the double-submit CSRF token in X-CSRF-Token for cross-origin SPAs."""
    csrf_val = request.cookies.get(CSRF_COOKIE_NAME)
    if csrf_val:
        response.headers["X-CSRF-Token"] = csrf_val
        return csrf_val
    if request.cookies.get(ACCESS_COOKIE_NAME) or request.cookies.get(REFRESH_COOKIE_NAME):
        csrf_val = secrets.token_urlsafe(32)
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=csrf_val,
            httponly=False,
            secure=cookie_secure_flag(),
            samesite=cookie_samesite(),
            max_age=int(settings.REFRESH_TOKEN_EXPIRE_DAYS) * 86400,
            path="/",
            domain=getattr(settings, "COOKIE_DOMAIN", None) or None,
        )
        response.headers["X-CSRF-Token"] = csrf_val
        return csrf_val
    return None


def clear_auth_cookies(response: Response) -> None:
    domain = getattr(settings, "COOKIE_DOMAIN", None) or None
    response.delete_cookie(key=ACCESS_COOKIE_NAME, path="/api", domain=domain)
    response.delete_cookie(key=REFRESH_COOKIE_NAME, path="/api/auth", domain=domain)
    response.delete_cookie(key=CSRF_COOKIE_NAME, path="/", domain=domain)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except Exception:
        return False


def get_password_hash(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    to_encode.setdefault("type", "access")
    to_encode.setdefault("jti", str(uuid.uuid4()))
    to_encode.setdefault("iat", int(now.timestamp()))
    expire = now + (expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def create_refresh_token(
    data: dict,
    expires_delta: Optional[timedelta] = None,
    family_id: Optional[str] = None,
) -> str:
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    to_encode["type"] = "refresh"
    to_encode.setdefault("jti", str(uuid.uuid4()))
    to_encode["family_id"] = family_id or str(uuid.uuid4())
    to_encode.setdefault("iat", int(now.timestamp()))
    expire = now + (expires_delta or timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def extract_access_token(request: Request, bearer_token: Optional[str]) -> Optional[str]:
    if bearer_token:
        return bearer_token.strip()
    cookie_tok = request.cookies.get(ACCESS_COOKIE_NAME)
    if cookie_tok:
        return cookie_tok.strip()
    return None


async def get_current_user_email(
    request: Request,
    token: Optional[str] = Depends(oauth2_scheme),
) -> str:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    resolved_token = extract_access_token(request, token)
    if not resolved_token:
        raise credentials_exception
    try:
        payload = jwt.decode(
            resolved_token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
        )
        if payload.get("type") != "access":
            raise credentials_exception
        jti = payload.get("jti")
        if jti and await is_access_jti_revoked(str(jti)):
            raise credentials_exception
        if await is_token_revoked_for_user(payload.get("user_id"), payload.get("iat")):
            raise credentials_exception
        email: Optional[str] = payload.get("sub")
        if email is None:
            raise credentials_exception
        return email
    except jwt.PyJWTError:
        raise credentials_exception


async def get_current_user(
    request: Request,
    token: Optional[str] = Depends(oauth2_scheme),
) -> dict:
    email = await get_current_user_email(request, token)
    from ..database import get_database

    db = get_database()
    user = await db.users.find_one({"email": email})
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if not user.get("is_active", True):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Inactive user")
    return user
