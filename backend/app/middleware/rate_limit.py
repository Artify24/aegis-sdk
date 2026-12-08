"""Cluster-aware slowapi rate limiter (uses REDIS_URL when configured & available)."""

from __future__ import annotations

import logging

from slowapi import Limiter
from slowapi.util import get_remote_address

from app.services.redis_service import effective_redis_url

logger = logging.getLogger(__name__)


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


def _create_limiter() -> Limiter:
    storage_uri = _resolve_storage_uri()
    try:
        return Limiter(key_func=get_remote_address, storage_uri=storage_uri)
    except Exception as exc:
        logger.warning("Invalid rate limiter storage URI (%s); falling back to memory://", exc)
        return Limiter(key_func=get_remote_address, storage_uri="memory://")


limiter = _create_limiter()
