"""Cluster-aware slowapi rate limiter (uses REDIS_URL when configured & available)."""

from __future__ import annotations

import logging
import os

from slowapi import Limiter
from slowapi.util import get_remote_address

from app.config import settings

logger = logging.getLogger(__name__)


def _resolve_storage_uri() -> str:
    redis_url = (os.environ.get("REDIS_URL") or settings.REDIS_URL or "").strip()
    if not redis_url:
        return "memory://"
    try:
        import redis  # noqa: F401
        return redis_url
    except Exception:
        logger.warning("REDIS_URL is set but 'redis' package is missing; slowapi falling back to memory://")
        return "memory://"


limiter = Limiter(key_func=get_remote_address, storage_uri=_resolve_storage_uri())
