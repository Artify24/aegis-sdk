"""Double-submit CSRF & Origin check middleware for cookie-authenticated mutations."""

from __future__ import annotations

import hmac
from typing import Iterable

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.config import settings
from app.services.auth_service import (
    ACCESS_COOKIE_NAME,
    CSRF_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
)

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
_EXEMPT_PATHS = frozenset({
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
    "/api/auth/verify-email",
    "/api/auth/mfa/challenge",
    "/api/sdk/auth",
})


class CSRFMiddleware(BaseHTTPMiddleware):
    """Enforce X-CSRF-Token matching when browser requests rely on auth cookies."""

    def __init__(self, app, allowed_origins: Iterable[str] = ()) -> None:
        super().__init__(app)
        self.allowed_origins = {o.rstrip("/") for o in allowed_origins if o}

    async def dispatch(self, request: Request, call_next):
        if not getattr(settings, "CSRF_PROTECTION_ENABLED", True):
            return await call_next(request)

        if request.method.upper() in _SAFE_METHODS:
            return await call_next(request)

        path = request.url.path.rstrip("/") or "/"
        if path in _EXEMPT_PATHS or path.startswith("/api/sdk/"):
            return await call_next(request)

        # Explicit Bearer auth (CLI, SDK, automated API tests) is immune to CSRF.
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            return await call_next(request)

        has_auth_cookie = bool(
            request.cookies.get(ACCESS_COOKIE_NAME)
            or request.cookies.get(REFRESH_COOKIE_NAME)
        )
        if not has_auth_cookie:
            return await call_next(request)

        origin = request.headers.get("Origin")
        if origin and self.allowed_origins and origin.rstrip("/") not in self.allowed_origins:
            return JSONResponse(
                status_code=403,
                content={"detail": "CSRF origin validation failed"},
            )

        csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME) or ""
        csrf_header = request.headers.get("X-CSRF-Token") or ""
        if not csrf_cookie or not csrf_header or not hmac.compare_digest(csrf_cookie, csrf_header):
            return JSONResponse(
                status_code=403,
                content={"detail": "CSRF token missing or invalid"},
            )

        return await call_next(request)
