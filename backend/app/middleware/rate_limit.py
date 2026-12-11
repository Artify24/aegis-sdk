"""Cluster-aware slowapi rate limiter (uses REDIS_URL when configured & available)."""

from __future__ import annotations

import hashlib
import logging
import os

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.middleware.base import BaseHTTPMiddleware

from app.services.redis_service import effective_redis_url

logger = logging.getLogger(__name__)

MAX_REQUEST_BODY_BYTES = int(os.getenv("AEGIS_MAX_REQUEST_BODY_BYTES", str(2 * 1024 * 1024)))


def get_sdk_rate_limit_key(request: Request) -> str:
    """Rate-limit key scoped by SDK bearer credential / project header, falling back to IP."""
    auth = request.headers.get("Authorization") or ""
    if auth.startswith("Bearer "):
        token = auth.split(" ", 1)[1].strip()
        if token:
            return "sdk:" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    proj = request.headers.get("X-Project-ID")
    if proj:
        return f"proj:{proj.strip()}"
    return get_remote_address(request)


class MaxBodySizeMiddleware(BaseHTTPMiddleware):
    """Reject oversized request bodies early with 413 Payload Too Large."""

    def __init__(self, app, max_bytes: int = MAX_REQUEST_BODY_BYTES) -> None:
        super().__init__(app)
        self.max_bytes = max(1024, int(max_bytes))

    async def dispatch(self, request: Request, call_next):
        cl = request.headers.get("content-length")
        if cl is not None:
            try:
                if int(cl) > self.max_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": f"Request body exceeds maximum allowed size ({self.max_bytes} bytes)."},
                    )
            except ValueError:
                pass
        return await call_next(request)


def _resolve_storage_uri() -> str:
    redis_url = effective_redis_url()
    if not redis_url:
        return "memory://"
    try:
        import redis  # noqa: F401
        return redis_url
    except Exception:
        logger.warning("REDIS_URL is set but 'redis' package is missing; slowapi falling back to memory://")
        return "memory://"


def _create_limiter(key_func=get_remote_address) -> Limiter:
    storage_uri = _resolve_storage_uri()
    try:
        return Limiter(key_func=key_func, storage_uri=storage_uri)
    except Exception as exc:
        logger.warning("Invalid rate limiter storage URI (%s); falling back to memory://", exc)
        return Limiter(key_func=key_func, storage_uri="memory://")


limiter = _create_limiter(get_remote_address)
sdk_limiter = _create_limiter(get_sdk_rate_limit_key)
