"""Shared async Redis connection pool with safe in-memory fallback for single-node dev/tests."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime, timezone
import json
import logging
import os
import threading
import time
from typing import Any, Optional

from app.config import settings, strip_outer_quotes

logger = logging.getLogger(__name__)

_VALID_REDIS_SCHEMES = ("redis://", "rediss://", "unix://")

_redis_client: Optional[Any] = None
_redis_url_bound: Optional[str] = None
_redis_loop_id: Optional[int] = None
_redis_lock = threading.Lock()

# Single-process in-memory fallback when REDIS_URL is unset (or redis pkg absent in dev/tests).
_mem_lock = threading.Lock()
_mem_kv: dict[str, tuple[str, Optional[float]]] = {}
_mem_user_revoked_before: dict[str, float] = {}


def _now_ts() -> float:
    return time.time()


def _prune_mem_locked(now: float) -> None:
    expired = [k for k, (_, exp) in _mem_kv.items() if exp is not None and exp <= now]
    for k in expired:
        _mem_kv.pop(k, None)


def effective_redis_url() -> str:
    raw = strip_outer_quotes(os.environ.get("REDIS_URL")) or strip_outer_quotes(settings.REDIS_URL)
    if not raw:
        return ""
    if not raw.startswith(_VALID_REDIS_SCHEMES):
        logger.warning("Ignoring invalid REDIS_URL scheme (expected redis://, rediss://, or unix://)")
        return ""
    return raw


def _current_loop_id() -> Optional[int]:
    try:
        return id(asyncio.get_running_loop())
    except RuntimeError:
        return None


async def init_redis_pool() -> Optional[Any]:
    """Initialize the shared async Redis client pool if REDIS_URL is configured."""
    global _redis_client, _redis_url_bound, _redis_loop_id
    url = effective_redis_url()
    if not url:
        return None
    loop_id = _current_loop_id()
    stale_client: Optional[Any] = None
    with _redis_lock:
        if _redis_client is not None and _redis_url_bound == url and _redis_loop_id == loop_id:
            return _redis_client
        stale_client = _redis_client
        _redis_client = None
        _redis_url_bound = None
        _redis_loop_id = None
    if stale_client is not None:
        with suppress(Exception):
            await stale_client.aclose()
    try:
        import redis.asyncio as aioredis  # type: ignore[import-not-found]

        client = aioredis.from_url(
            url,
            decode_responses=True,
            max_connections=50,
            socket_connect_timeout=5.0,
            socket_timeout=5.0,
        )
        with _redis_lock:
            _redis_client = client
            _redis_url_bound = url
            _redis_loop_id = loop_id
        return client
    except Exception as exc:
        logger.warning("Failed to initialize Redis pool: %s", exc)
        return None


async def get_redis_client() -> Optional[Any]:
    """Return the shared async Redis client if configured and bound to the active loop."""
    url = effective_redis_url()
    if not url:
        return None
    loop_id = _current_loop_id()
    if _redis_client is not None and _redis_url_bound == url and _redis_loop_id == loop_id:
        return _redis_client
    return await init_redis_pool()


async def close_redis_pool() -> None:
    """Close the shared async Redis pool cleanly during shutdown."""
    global _redis_client, _redis_url_bound, _redis_loop_id
    with _redis_lock:
        client = _redis_client
        _redis_client = None
        _redis_url_bound = None
        _redis_loop_id = None
    if client is not None:
        with suppress(Exception):
            await client.aclose()


def reset_in_memory_auth_state() -> None:
    """Clear in-memory ticket/revocation state (for tests)."""
    with _mem_lock:
        _mem_kv.clear()
        _mem_user_revoked_before.clear()


async def _setex(key: str, ttl_seconds: int, value: str) -> None:
    ttl = max(1, int(ttl_seconds))
    client = await get_redis_client()
    if client is not None:
        try:
            await client.setex(key, ttl, value)
            return
        except Exception as exc:
            logger.debug("Redis SETEX failed (%s), falling back to memory: %s", key, exc)
    now = _now_ts()
    with _mem_lock:
        _prune_mem_locked(now)
        _mem_kv[key] = (value, now + ttl)


async def _get(key: str) -> Optional[str]:
    client = await get_redis_client()
    if client is not None:
        try:
            return await client.get(key)
        except Exception as exc:
            logger.debug("Redis GET failed (%s), falling back to memory: %s", key, exc)
    now = _now_ts()
    with _mem_lock:
        _prune_mem_locked(now)
        item = _mem_kv.get(key)
        return item[0] if item is not None else None


async def _getdel(key: str) -> Optional[str]:
    client = await get_redis_client()
    if client is not None:
        try:
            if hasattr(client, "getdel"):
                return await client.getdel(key)
            pipe = client.pipeline()
            pipe.get(key)
            pipe.delete(key)
            val, _ = await pipe.execute()
            return val
        except Exception as exc:
            logger.debug("Redis GETDEL failed (%s), falling back to memory: %s", key, exc)
    now = _now_ts()
    with _mem_lock:
        _prune_mem_locked(now)
        item = _mem_kv.pop(key, None)
        return item[0] if item is not None else None


async def _setnx_ex(key: str, ttl_seconds: int, value: str) -> bool:
    ttl = max(1, int(ttl_seconds))
    client = await get_redis_client()
    if client is not None:
        try:
            res = await client.set(key, value, ex=ttl, nx=True)
            return bool(res)
        except Exception as exc:
            logger.debug("Redis SET NX failed (%s), falling back to memory: %s", key, exc)
    now = _now_ts()
    with _mem_lock:
        _prune_mem_locked(now)
        if key in _mem_kv:
            return False
        _mem_kv[key] = (value, now + ttl)
        return True


# ---------------------------------------------------------------------------
# Opaque single-use WebSocket tickets
# ---------------------------------------------------------------------------


async def store_ws_ticket(
    ticket: str,
    payload: dict[str, Any],
    *,
    ttl_seconds: int = 30,
) -> None:
    await _setex(f"aegis:ws_ticket:{ticket}", ttl_seconds, json.dumps(payload))


async def consume_ws_ticket(ticket: str) -> Optional[dict[str, Any]]:
    if not ticket or not ticket.strip():
        return None
    raw = await _getdel(f"aegis:ws_ticket:{ticket.strip()}")
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Refresh token rotation & access/session revocation
# ---------------------------------------------------------------------------


async def mark_refresh_jti_used(jti: str, family_id: str, ttl_seconds: int) -> bool:
    """Atomically mark refresh *jti* as used. Returns False if already used (replay)."""
    if not jti:
        return False
    return await _setnx_ex(f"aegis:rt_used:{jti}", ttl_seconds, family_id or "1")


async def revoke_refresh_family(family_id: str, ttl_seconds: int) -> None:
    if not family_id:
        return
    await _setex(f"aegis:rt_revoked_fam:{family_id}", ttl_seconds, "1")


async def is_refresh_family_revoked(family_id: str) -> bool:
    if not family_id:
        return False
    return (await _get(f"aegis:rt_revoked_fam:{family_id}")) is not None


async def revoke_access_jti(jti: str, ttl_seconds: int) -> None:
    if not jti:
        return
    await _setex(f"aegis:at_revoked:{jti}", ttl_seconds, "1")


async def is_access_jti_revoked(jti: str) -> bool:
    if not jti:
        return False
    return (await _get(f"aegis:at_revoked:{jti}")) is not None


async def revoke_user_tokens_before(user_id: str, cutoff_ts: Optional[float] = None, ttl_seconds: int = 86400 * 8) -> None:
    """Invalidate all tokens for *user_id* issued before *cutoff_ts*."""
    if not user_id:
        return
    ts = float(cutoff_ts if cutoff_ts is not None else _now_ts())
    await _setex(f"aegis:user_revoked_before:{user_id}", ttl_seconds, str(ts))
    with _mem_lock:
        _mem_user_revoked_before[user_id] = ts


async def is_token_revoked_for_user(user_id: Optional[str], iat: Optional[Any]) -> bool:
    if not user_id or iat is None:
        return False
    try:
        iat_val = float(iat)
    except (TypeError, ValueError):
        return False
    raw = await _get(f"aegis:user_revoked_before:{user_id}")
    if raw is not None:
        try:
            if iat_val < float(raw):
                return True
        except ValueError:
            pass
    with _mem_lock:
        cutoff = _mem_user_revoked_before.get(user_id)
        if cutoff is not None and iat_val < cutoff:
            return True
    return False
