"""Exactly-once Effect Ledger keyed by (batch_id, tool_call_id) for safe tool resume."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import threading
from typing import Any, Optional, Protocol

from .mongo_parked_ledger import create_mongo_database

logger = logging.getLogger("aegis.runtime.stores.effect_ledger")

EFFECT_IN_PROGRESS = "IN_PROGRESS"
EFFECT_COMPLETED = "COMPLETED"
EFFECT_FAILED = "FAILED"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class EffectRecord:
    """Recorded side-effect execution keyed by (batch_id, tool_call_id)."""

    batch_id: str
    tool_call_id: str
    status: str = EFFECT_IN_PROGRESS
    output: Optional[str] = None
    error: Optional[str] = None
    owner: str = ""
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "tool_call_id": self.tool_call_id,
            "status": self.status,
            "output": self.output,
            "error": self.error,
            "owner": self.owner,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EffectRecord":
        return cls(
            batch_id=str(data.get("batch_id") or ""),
            tool_call_id=str(data.get("tool_call_id") or ""),
            status=str(data.get("status") or EFFECT_IN_PROGRESS),
            output=data.get("output"),
            error=data.get("error"),
            owner=str(data.get("owner") or ""),
            created_at=str(data.get("created_at") or _utc_now_iso()),
            updated_at=str(data.get("updated_at") or _utc_now_iso()),
        )


class EffectLedger(Protocol):
    """Contract for exactly-once tool effect tracking."""

    def try_begin(
        self, batch_id: str, tool_call_id: str, *, owner: str = ""
    ) -> tuple[bool, Optional[EffectRecord]]: ...
    def mark_completed(
        self, batch_id: str, tool_call_id: str, output: Optional[str] = None
    ) -> Optional[EffectRecord]: ...
    def mark_failed(
        self, batch_id: str, tool_call_id: str, error: str = ""
    ) -> Optional[EffectRecord]: ...
    def get(self, batch_id: str, tool_call_id: str) -> Optional[EffectRecord]: ...


class InMemoryEffectLedger:
    """Thread-safe in-memory EffectLedger."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[tuple[str, str], EffectRecord] = {}

    def try_begin(
        self, batch_id: str, tool_call_id: str, *, owner: str = ""
    ) -> tuple[bool, Optional[EffectRecord]]:
        key = (batch_id, tool_call_id)
        with self._lock:
            existing = self._records.get(key)
            if existing is not None:
                if existing.status in (EFFECT_COMPLETED, EFFECT_IN_PROGRESS):
                    return False, existing
                existing.status = EFFECT_IN_PROGRESS
                existing.owner = owner
                existing.updated_at = _utc_now_iso()
                return True, existing
            rec = EffectRecord(batch_id=batch_id, tool_call_id=tool_call_id, owner=owner)
            self._records[key] = rec
            return True, rec

    def mark_completed(
        self, batch_id: str, tool_call_id: str, output: Optional[str] = None
    ) -> Optional[EffectRecord]:
        with self._lock:
            rec = self._records.get((batch_id, tool_call_id))
            if rec is None:
                rec = EffectRecord(
                    batch_id=batch_id,
                    tool_call_id=tool_call_id,
                    status=EFFECT_COMPLETED,
                    output=output,
                )
                self._records[(batch_id, tool_call_id)] = rec
                return rec
            rec.status = EFFECT_COMPLETED
            rec.output = output
            rec.error = None
            rec.updated_at = _utc_now_iso()
            return rec

    def mark_failed(
        self, batch_id: str, tool_call_id: str, error: str = ""
    ) -> Optional[EffectRecord]:
        with self._lock:
            rec = self._records.get((batch_id, tool_call_id))
            if rec is None:
                return None
            rec.status = EFFECT_FAILED
            rec.error = error
            rec.updated_at = _utc_now_iso()
            return rec

    def get(self, batch_id: str, tool_call_id: str) -> Optional[EffectRecord]:
        with self._lock:
            return self._records.get((batch_id, tool_call_id))


class MongoEffectLedger:
    """Durable MongoDB EffectLedger with atomic CAS claim by (batch_id, tool_call_id)."""

    def __init__(
        self,
        collection: Any = None,
        *,
        mongo_uri: Optional[str] = None,
        db_name: str = "aegis_runtime",
        collection_name: str = "aegis_effect_ledger",
        ttl_seconds: int = 86400 * 7,
        auto_index: bool = True,
    ) -> None:
        if collection is None:
            uri = mongo_uri or os.getenv("AEGIS_MONGO_URI") or os.getenv("AEGIS_STATE_URL")
            if not uri:
                raise ValueError("MongoEffectLedger requires a Mongo collection or mongo_uri.")
            db = create_mongo_database(uri, db_name=db_name)
            collection = db[collection_name]
        self._col = collection
        self._ttl = max(60, int(ttl_seconds))
        self._lock = threading.RLock()
        if auto_index:
            self.ensure_indexes()

    def ensure_indexes(self) -> None:
        if not hasattr(self._col, "create_index"):
            return
        try:
            self._col.create_index([("batch_id", 1), ("tool_call_id", 1)], unique=True)
            self._col.create_index("expires_at_dt", expireAfterSeconds=0)
        except Exception:
            logger.debug("MongoEffectLedger.ensure_indexes partial", exc_info=True)

    def try_begin(
        self, batch_id: str, tool_call_id: str, *, owner: str = ""
    ) -> tuple[bool, Optional[EffectRecord]]:
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        exp_dt = now + timedelta(seconds=self._ttl)
        with self._lock:
            existing = self.get(batch_id, tool_call_id)
            if existing is not None:
                if existing.status in (EFFECT_COMPLETED, EFFECT_IN_PROGRESS):
                    return False, existing
                updated = self._col.find_one_and_update(
                    {"batch_id": batch_id, "tool_call_id": tool_call_id, "status": EFFECT_FAILED},
                    {
                        "$set": {
                            "status": EFFECT_IN_PROGRESS,
                            "owner": owner,
                            "updated_at": now_iso,
                            "expires_at_dt": exp_dt,
                        }
                    },
                    return_document=True,
                )
                if updated is None:
                    return False, self.get(batch_id, tool_call_id)
                return True, EffectRecord.from_dict(updated)

            rec = EffectRecord(
                batch_id=batch_id,
                tool_call_id=tool_call_id,
                status=EFFECT_IN_PROGRESS,
                owner=owner,
                created_at=now_iso,
                updated_at=now_iso,
            )
            doc = rec.to_dict()
            doc["expires_at_dt"] = exp_dt
            try:
                self._col.insert_one(doc)
                return True, rec
            except Exception:
                return False, self.get(batch_id, tool_call_id)

    def mark_completed(
        self, batch_id: str, tool_call_id: str, output: Optional[str] = None
    ) -> Optional[EffectRecord]:
        now_iso = _utc_now_iso()
        updated = self._col.find_one_and_update(
            {"batch_id": batch_id, "tool_call_id": tool_call_id},
            {
                "$set": {
                    "status": EFFECT_COMPLETED,
                    "output": output,
                    "error": None,
                    "updated_at": now_iso,
                }
            },
            return_document=True,
        )
        return EffectRecord.from_dict(updated) if updated else None

    def mark_failed(
        self, batch_id: str, tool_call_id: str, error: str = ""
    ) -> Optional[EffectRecord]:
        now_iso = _utc_now_iso()
        updated = self._col.find_one_and_update(
            {"batch_id": batch_id, "tool_call_id": tool_call_id},
            {
                "$set": {
                    "status": EFFECT_FAILED,
                    "error": error,
                    "updated_at": now_iso,
                }
            },
            return_document=True,
        )
        return EffectRecord.from_dict(updated) if updated else None

    def get(self, batch_id: str, tool_call_id: str) -> Optional[EffectRecord]:
        doc = self._col.find_one({"batch_id": batch_id, "tool_call_id": tool_call_id})
        return EffectRecord.from_dict(doc) if doc else None


class RedisEffectLedger:
    """Multi-node EffectLedger backed by Redis SET NX + TTL."""

    def __init__(
        self,
        redis_client: Any,
        *,
        key_prefix: str = "aegis:effect",
        ttl_seconds: int = 86400 * 7,
    ) -> None:
        self._redis = redis_client
        self._prefix = key_prefix.rstrip(":")
        self._ttl = max(60, int(ttl_seconds))

    def _key(self, batch_id: str, tool_call_id: str) -> str:
        return f"{self._prefix}:{batch_id}:{tool_call_id}"

    def try_begin(
        self, batch_id: str, tool_call_id: str, *, owner: str = ""
    ) -> tuple[bool, Optional[EffectRecord]]:
        rec = EffectRecord(batch_id=batch_id, tool_call_id=tool_call_id, owner=owner)
        payload = json.dumps(rec.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")
        acquired = bool(self._redis.set(self._key(batch_id, tool_call_id), payload, nx=True, ex=self._ttl))
        if acquired:
            return True, rec
        return False, self.get(batch_id, tool_call_id)

    def mark_completed(
        self, batch_id: str, tool_call_id: str, output: Optional[str] = None
    ) -> Optional[EffectRecord]:
        existing = self.get(batch_id, tool_call_id) or EffectRecord(
            batch_id=batch_id, tool_call_id=tool_call_id
        )
        existing.status = EFFECT_COMPLETED
        existing.output = output
        existing.error = None
        existing.updated_at = _utc_now_iso()
        payload = json.dumps(existing.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")
        self._redis.set(self._key(batch_id, tool_call_id), payload, ex=self._ttl)
        return existing

    def mark_failed(
        self, batch_id: str, tool_call_id: str, error: str = ""
    ) -> Optional[EffectRecord]:
        existing = self.get(batch_id, tool_call_id)
        if existing is None:
            return None
        existing.status = EFFECT_FAILED
        existing.error = error
        existing.updated_at = _utc_now_iso()
        payload = json.dumps(existing.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")
        self._redis.set(self._key(batch_id, tool_call_id), payload, ex=self._ttl)
        return existing

    def get(self, batch_id: str, tool_call_id: str) -> Optional[EffectRecord]:
        raw = self._redis.get(self._key(batch_id, tool_call_id))
        if not raw:
            return None
        txt = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
        return EffectRecord.from_dict(json.loads(txt))
