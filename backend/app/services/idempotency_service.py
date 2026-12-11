"""Idempotency key lookup and atomic persistence for backend API endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from typing import Any, Optional

from fastapi import HTTPException


def compute_request_hash(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


async def get_idempotent_response(
    db: Any,
    *,
    scope_id: str,
    resource: str,
    idempotency_key: Optional[str],
    request_hash: str,
) -> Optional[dict[str, Any]]:
    """Return stored idempotent response dict if key was already processed, or raise 409 on payload mismatch."""
    key = str(idempotency_key or "").strip()
    if not key or not hasattr(db, "idempotency_records"):
        return None
    existing = await db.idempotency_records.find_one(
        {
            "scope_id": scope_id,
            "resource": resource,
            "idempotency_key": key,
        }
    )
    if existing is None:
        return None
    if existing.get("request_hash") and existing["request_hash"] != request_hash:
        raise HTTPException(
            status_code=409,
            detail=f"Idempotency-Key '{key}' reused with a different request payload.",
        )
    return existing.get("response_body")


async def record_idempotent_response(
    db: Any,
    *,
    scope_id: str,
    resource: str,
    idempotency_key: Optional[str],
    request_hash: str,
    response_body: Any,
    status_code: int = 200,
    ttl_seconds: int = 86400,
) -> None:
    """Persist response for future idempotent retries (no-op if already recorded)."""
    key = str(idempotency_key or "").strip()
    if not key or not hasattr(db, "idempotency_records"):
        return
    now = datetime.now(timezone.utc)
    await db.idempotency_records.update_one(
        {
            "scope_id": scope_id,
            "resource": resource,
            "idempotency_key": key,
        },
        {
            "$setOnInsert": {
                "scope_id": scope_id,
                "resource": resource,
                "idempotency_key": key,
                "request_hash": request_hash,
                "response_body": response_body,
                "status_code": status_code,
                "created_at": now,
                "expires_at": now + timedelta(seconds=max(60, int(ttl_seconds))),
            }
        },
        upsert=True,
    )
