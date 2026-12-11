"""MongoDB-backed durable PendingHitlStore with atomic CAS transitions and TTL."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
from typing import Any, Optional

from ...hitl.parked import _parse_iso_dt, _utc_now_iso
from ...hitl.pending_store import PendingHitlRecord
from .mongo_parked_ledger import create_mongo_database

logger = logging.getLogger("aegis.runtime.stores.mongo_pending_hitl")


class MongoPendingHitlStore:
    """Durable MongoDB PendingHitlStore with CAS status updates and TTL cleanup."""

    def __init__(
        self,
        collection: Any = None,
        *,
        mongo_uri: Optional[str] = None,
        db_name: str = "aegis_runtime",
        collection_name: str = "aegis_pending_hitl",
        default_ttl_seconds: int = 900,
        auto_index: bool = True,
    ) -> None:
        if collection is None:
            uri = mongo_uri or os.getenv("AEGIS_MONGO_URI") or os.getenv("AEGIS_STATE_URL")
            if not uri:
                raise ValueError("MongoPendingHitlStore requires a Mongo collection or mongo_uri.")
            db = create_mongo_database(uri, db_name=db_name)
            collection = db[collection_name]

        self._col = collection
        self._default_ttl = max(1, int(default_ttl_seconds))
        if auto_index:
            self.ensure_indexes()

    def ensure_indexes(self) -> None:
        if not hasattr(self._col, "create_index"):
            return
        try:
            self._col.create_index("session_key", unique=True)
            self._col.create_index([("workspace_id", 1), ("project_id", 1), ("session_id", 1)])
            self._col.create_index([("execution_id", 1), ("batch_id", 1)])
            self._col.create_index("expires_at_dt", expireAfterSeconds=0)
        except Exception:
            logger.debug("MongoPendingHitlStore.ensure_indexes skipped or partial", exc_info=True)

    def _to_doc(self, record: PendingHitlRecord) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        exp_dt = _parse_iso_dt(record.expires_at)
        if exp_dt is None:
            exp_dt = now + timedelta(seconds=self._default_ttl)
            record.expires_at = exp_dt.isoformat()
        record.updated_at = now.isoformat()
        doc = record.to_dict()
        doc["expires_at_dt"] = exp_dt
        return doc

    def put(self, record: PendingHitlRecord) -> PendingHitlRecord:
        doc = self._to_doc(record)
        self._col.update_one(
            {"session_key": record.session_key},
            {"$set": doc},
            upsert=True,
        )
        return record

    def get(self, session_key: str) -> Optional[PendingHitlRecord]:
        now = datetime.now(timezone.utc)
        doc = self._col.find_one({"session_key": session_key})
        if not doc:
            return None
        rec = PendingHitlRecord.from_dict(doc)
        if rec.status == "PENDING" and rec.is_expired(now):
            self.update_status(session_key, "EXPIRED", expected_status="PENDING")
            return None
        if rec.status != "PENDING":
            return None
        return rec

    def update_status(
        self,
        session_key: str,
        new_status: str,
        *,
        expected_status: str = "PENDING",
    ) -> Optional[PendingHitlRecord]:
        norm_new = str(new_status or "").strip().upper()
        norm_exp = str(expected_status or "PENDING").strip().upper()
        now_iso = _utc_now_iso()
        updated = self._col.find_one_and_update(
            {"session_key": session_key, "status": norm_exp},
            {
                "$set": {
                    "status": norm_new,
                    "pending_approval": norm_new == "PENDING",
                    "updated_at": now_iso,
                }
            },
            return_document=True,
        )
        if updated is None:
            return None
        return PendingHitlRecord.from_dict(updated)

    def delete(self, session_key: str) -> bool:
        res = self._col.delete_one({"session_key": session_key})
        return bool(getattr(res, "deleted_count", 0))

    def cleanup_expired(self, now: Optional[datetime] = None) -> int:
        ref = now or datetime.now(timezone.utc)
        res = self._col.delete_many({"expires_at_dt": {"$lte": ref}})
        return int(getattr(res, "deleted_count", 0))

    def list_active(self) -> list[PendingHitlRecord]:
        now = datetime.now(timezone.utc)
        cursor = self._col.find(
            {
                "status": "PENDING",
                "expires_at_dt": {"$gt": now},
            }
        )
        return [PendingHitlRecord.from_dict(d) for d in cursor]
