"""Durable Telemetry Outbox stores (InMemory, File, MongoDB) with retry & dead-letter."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, Optional, Protocol

from .mongo_parked_ledger import create_mongo_database

logger = logging.getLogger("aegis.runtime.stores.telemetry_outbox")

OUTBOX_PENDING = "pending"
OUTBOX_INFLIGHT = "inflight"
OUTBOX_SENT = "sent"
OUTBOX_FAILED = "failed"
OUTBOX_DEAD_LETTER = "dead_letter"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _parse_iso(raw: Optional[str]) -> Optional[datetime]:
    val = str(raw or "").strip()
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def compute_payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(slots=True)
class OutboxRecord:
    """Outbox record representing a durable telemetry upload job."""

    event_id: str
    execution_id: str
    payload: dict[str, Any]
    payload_hash: str = ""
    status: str = OUTBOX_PENDING
    attempts: int = 0
    max_attempts: int = 5
    next_retry_at: str = field(default_factory=_utc_now_iso)
    last_error: Optional[str] = None
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)

    def __post_init__(self) -> None:
        if not self.payload_hash:
            self.payload_hash = compute_payload_hash(self.payload)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "execution_id": self.execution_id,
            "payload": dict(self.payload),
            "payload_hash": self.payload_hash,
            "status": self.status,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "next_retry_at": self.next_retry_at,
            "last_error": self.last_error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OutboxRecord":
        return cls(
            event_id=str(data.get("event_id") or ""),
            execution_id=str(data.get("execution_id") or ""),
            payload=dict(data.get("payload") or {}),
            payload_hash=str(data.get("payload_hash") or ""),
            status=str(data.get("status") or OUTBOX_PENDING),
            attempts=int(data.get("attempts") or 0),
            max_attempts=int(data.get("max_attempts") or 5),
            next_retry_at=str(data.get("next_retry_at") or _utc_now_iso()),
            last_error=data.get("last_error"),
            created_at=str(data.get("created_at") or _utc_now_iso()),
            updated_at=str(data.get("updated_at") or _utc_now_iso()),
        )


class TelemetryOutboxStore(Protocol):
    """Persistence contract for durable telemetry outbox."""

    def enqueue(self, record: OutboxRecord) -> OutboxRecord: ...
    def claim_due(self, now: Optional[datetime] = None, limit: int = 20) -> list[OutboxRecord]: ...
    def mark_sent(self, event_id: str) -> Optional[OutboxRecord]: ...
    def mark_failed(
        self, event_id: str, error: str, *, backoff_seconds: Optional[float] = None
    ) -> Optional[OutboxRecord]: ...
    def get(self, event_id: str) -> Optional[OutboxRecord]: ...
    def list_by_status(self, status: str) -> list[OutboxRecord]: ...


class InMemoryTelemetryOutboxStore:
    """Thread-safe in-memory telemetry outbox for tests/ephemeral runs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, OutboxRecord] = {}

    def enqueue(self, record: OutboxRecord) -> OutboxRecord:
        with self._lock:
            existing = self._records.get(record.event_id)
            if existing is not None and existing.status == OUTBOX_SENT:
                return existing
            record.updated_at = _utc_now_iso()
            self._records[record.event_id] = record
            return record

    def claim_due(
        self,
        now: Optional[datetime] = None,
        limit: int = 20,
        *,
        inflight_timeout_seconds: float = 60.0,
    ) -> list[OutboxRecord]:
        ref = now or _utc_now()
        claimed: list[OutboxRecord] = []
        with self._lock:
            for rec in self._records.values():
                if rec.status == OUTBOX_INFLIGHT:
                    upd_dt = _parse_iso(rec.updated_at)
                    if upd_dt is None or (ref - upd_dt).total_seconds() < inflight_timeout_seconds:
                        continue
                    rec.status = OUTBOX_FAILED
                elif rec.status not in (OUTBOX_PENDING, OUTBOX_FAILED):
                    continue
                due_dt = _parse_iso(rec.next_retry_at)
                if due_dt is not None and due_dt > ref:
                    continue
                rec.status = OUTBOX_INFLIGHT
                rec.attempts += 1
                rec.updated_at = ref.isoformat()
                claimed.append(rec)
                if len(claimed) >= limit:
                    break
        return claimed

    def stats(self) -> dict[str, int]:
        counts = {
            OUTBOX_PENDING: 0,
            OUTBOX_INFLIGHT: 0,
            OUTBOX_SENT: 0,
            OUTBOX_FAILED: 0,
            OUTBOX_DEAD_LETTER: 0,
        }
        with self._lock:
            for rec in self._records.values():
                counts[rec.status] = counts.get(rec.status, 0) + 1
        return counts

    def mark_sent(self, event_id: str) -> Optional[OutboxRecord]:
        with self._lock:
            rec = self._records.get(event_id)
            if rec is None:
                return None
            rec.status = OUTBOX_SENT
            rec.last_error = None
            rec.updated_at = _utc_now_iso()
            return rec

    def mark_failed(
        self, event_id: str, error: str, *, backoff_seconds: Optional[float] = None
    ) -> Optional[OutboxRecord]:
        with self._lock:
            rec = self._records.get(event_id)
            if rec is None:
                return None
            now = _utc_now()
            rec.last_error = error
            rec.updated_at = now.isoformat()
            if rec.attempts >= rec.max_attempts:
                rec.status = OUTBOX_DEAD_LETTER
                logger.error(
                    "Telemetry outbox dead-lettered event_id=%s execution_id=%s attempts=%d error=%s",
                    rec.event_id,
                    rec.execution_id,
                    rec.attempts,
                    error,
                )
            else:
                rec.status = OUTBOX_FAILED
                delay = backoff_seconds if backoff_seconds is not None else min(300.0, 2.0 ** rec.attempts)
                rec.next_retry_at = (now + timedelta(seconds=delay)).isoformat()
            return rec

    def get(self, event_id: str) -> Optional[OutboxRecord]:
        with self._lock:
            return self._records.get(event_id)

    def list_by_status(self, status: str) -> list[OutboxRecord]:
        with self._lock:
            return [r for r in self._records.values() if r.status == status]


class FileTelemetryOutboxStore(InMemoryTelemetryOutboxStore):
    """Crash-safe local file-backed telemetry outbox (atomic replace)."""

    def __init__(self, path: str | Path) -> None:
        super().__init__()
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = self._path.read_text(encoding="utf-8").strip()
            if not raw:
                return
            data = json.loads(raw)
            for item in data.get("records", []):
                rec = OutboxRecord.from_dict(item)
                # Recover any inflight records from a previous crashed process
                if rec.status == OUTBOX_INFLIGHT:
                    rec.status = OUTBOX_PENDING
                self._records[rec.event_id] = rec
        except Exception:
            logger.warning("Failed to load FileTelemetryOutboxStore from %s", self._path, exc_info=True)

    def _flush(self) -> None:
        with self._lock:
            # Keep already-sent history bounded so telemetry_outbox.json stays tiny and fast.
            sent_recs = [r for r in self._records.values() if r.status == OUTBOX_SENT]
            if len(sent_recs) > 25:
                sent_recs.sort(key=lambda r: r.updated_at)
                for old in sent_recs[:-25]:
                    self._records.pop(old.event_id, None)
            payload = {"records": [r.to_dict() for r in self._records.values()]}
            tmp = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
            os.replace(tmp, self._path)

    def enqueue(self, record: OutboxRecord) -> OutboxRecord:
        with self._lock:
            res = super().enqueue(record)
            self._flush()
            return res

    def claim_due(
        self,
        now: Optional[datetime] = None,
        limit: int = 20,
        *,
        inflight_timeout_seconds: float = 60.0,
    ) -> list[OutboxRecord]:
        with self._lock:
            res = super().claim_due(
                now=now,
                limit=limit,
                inflight_timeout_seconds=inflight_timeout_seconds,
            )
            if res:
                self._flush()
            return res

    def mark_sent(self, event_id: str) -> Optional[OutboxRecord]:
        with self._lock:
            res = super().mark_sent(event_id)
            self._flush()
            return res

    def mark_failed(
        self, event_id: str, error: str, *, backoff_seconds: Optional[float] = None
    ) -> Optional[OutboxRecord]:
        with self._lock:
            res = super().mark_failed(event_id, error, backoff_seconds=backoff_seconds)
            self._flush()
            return res


class MongoTelemetryOutboxStore:
    """Durable MongoDB telemetry outbox with atomic claim, retry backoff, and dead-letter."""

    def __init__(
        self,
        collection: Any = None,
        *,
        mongo_uri: Optional[str] = None,
        db_name: str = "aegis_runtime",
        collection_name: str = "aegis_telemetry_outbox",
        sent_ttl_seconds: int = 86400 * 7,
        auto_index: bool = True,
    ) -> None:
        if collection is None:
            uri = mongo_uri or os.getenv("AEGIS_MONGO_URI") or os.getenv("AEGIS_STATE_URL")
            if not uri:
                raise ValueError("MongoTelemetryOutboxStore requires a Mongo collection or mongo_uri.")
            db = create_mongo_database(uri, db_name=db_name)
            collection = db[collection_name]

        self._col = collection
        self._sent_ttl = max(60, int(sent_ttl_seconds))
        if auto_index:
            self.ensure_indexes()

    def ensure_indexes(self) -> None:
        if not hasattr(self._col, "create_index"):
            return
        try:
            self._col.create_index("event_id", unique=True)
            self._col.create_index([("status", 1), ("next_retry_at_dt", 1)])
            self._col.create_index("execution_id")
            self._col.create_index("sent_expire_at", expireAfterSeconds=0)
        except Exception:
            logger.debug("MongoTelemetryOutboxStore.ensure_indexes skipped or partial", exc_info=True)

    def enqueue(self, record: OutboxRecord) -> OutboxRecord:
        now = _utc_now()
        due_dt = _parse_iso(record.next_retry_at) or now
        doc = record.to_dict()
        doc["next_retry_at_dt"] = due_dt
        doc["updated_at"] = now.isoformat()
        # Idempotent: do not overwrite if already sent
        self._col.update_one(
            {"event_id": record.event_id},
            {"$setOnInsert": doc},
            upsert=True,
        )
        return record

    def claim_due(self, now: Optional[datetime] = None, limit: int = 20) -> list[OutboxRecord]:
        ref = now or _utc_now()
        claimed: list[OutboxRecord] = []
        for _ in range(max(1, int(limit))):
            doc = self._col.find_one_and_update(
                {
                    "status": {"$in": [OUTBOX_PENDING, OUTBOX_FAILED]},
                    "next_retry_at_dt": {"$lte": ref},
                },
                {
                    "$set": {
                        "status": OUTBOX_INFLIGHT,
                        "updated_at": ref.isoformat(),
                    },
                    "$inc": {"attempts": 1},
                },
                return_document=True,
            )
            if doc is None:
                break
            claimed.append(OutboxRecord.from_dict(doc))
        return claimed

    def mark_sent(self, event_id: str) -> Optional[OutboxRecord]:
        now = _utc_now()
        doc = self._col.find_one_and_update(
            {"event_id": event_id},
            {
                "$set": {
                    "status": OUTBOX_SENT,
                    "last_error": None,
                    "updated_at": now.isoformat(),
                    "sent_expire_at": now + timedelta(seconds=self._sent_ttl),
                }
            },
            return_document=True,
        )
        return OutboxRecord.from_dict(doc) if doc else None

    def mark_failed(
        self, event_id: str, error: str, *, backoff_seconds: Optional[float] = None
    ) -> Optional[OutboxRecord]:
        existing = self.get(event_id)
        if existing is None:
            return None
        now = _utc_now()
        is_dead = existing.attempts >= existing.max_attempts
        new_status = OUTBOX_DEAD_LETTER if is_dead else OUTBOX_FAILED
        delay = backoff_seconds if backoff_seconds is not None else min(300.0, 2.0 ** existing.attempts)
        next_dt = now + timedelta(seconds=delay)
        if is_dead:
            logger.error(
                "Telemetry outbox dead-lettered event_id=%s execution_id=%s attempts=%d error=%s",
                existing.event_id,
                existing.execution_id,
                existing.attempts,
                error,
            )
        doc = self._col.find_one_and_update(
            {"event_id": event_id},
            {
                "$set": {
                    "status": new_status,
                    "last_error": error,
                    "next_retry_at": next_dt.isoformat(),
                    "next_retry_at_dt": next_dt,
                    "updated_at": now.isoformat(),
                }
            },
            return_document=True,
        )
        return OutboxRecord.from_dict(doc) if doc else None

    def get(self, event_id: str) -> Optional[OutboxRecord]:
        doc = self._col.find_one({"event_id": event_id})
        return OutboxRecord.from_dict(doc) if doc else None

    def list_by_status(self, status: str) -> list[OutboxRecord]:
        return [OutboxRecord.from_dict(d) for d in self._col.find({"status": status})]
