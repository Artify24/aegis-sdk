"""MongoDB-backed durable ParkedLedger with atomic CAS lease claims."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
import secrets
from typing import Any, Optional
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ...hitl.parked import (
    ACTION_TERMINAL_STATES,
    PARKED_TERMINAL_STATES,
    ParkedAction,
    ParkedBatch,
    _parse_iso_dt,
    _utc_now_iso,
)
from ...models import ParkedState

logger = logging.getLogger("aegis.runtime.stores.mongo_parked_ledger")


def _derive_aes_key(raw_key: Optional[str]) -> Optional[bytes]:
    cleaned = str(raw_key or "").strip()
    if not cleaned:
        return None
    return hashlib.sha256(cleaned.encode("utf-8")).digest()


def _encrypt_payload(aes_key: bytes, payload: dict[str, Any]) -> str:
    nonce = secrets.token_bytes(12)
    plaintext = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ct = AESGCM(aes_key).encrypt(nonce, plaintext, b"aegis-mongo-parked-v1")
    return base64.b64encode(nonce + ct).decode("ascii")


def _decrypt_payload(aes_key: bytes, blob: str) -> dict[str, Any]:
    raw = base64.b64decode(blob.encode("ascii"))
    nonce, ct = raw[:12], raw[12:]
    plaintext = AESGCM(aes_key).decrypt(nonce, ct, b"aegis-mongo-parked-v1")
    return json.loads(plaintext.decode("utf-8"))


def create_mongo_database(
    mongo_uri: str,
    db_name: str = "aegis_runtime",
) -> Any:
    """Create a synchronous PyMongo Database handle with safe timeouts."""
    try:
        from pymongo import MongoClient  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "MongoDB state backend requires 'pymongo'. Install with: pip install pymongo"
        ) from exc

    client = MongoClient(
        mongo_uri,
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
        socketTimeoutMS=10000,
        retryWrites=True,
        retryReads=True,
        w="majority",
        readPreference="primaryPreferred",
    )
    return client[db_name]


class MongoParkedLedger:
    """Durable MongoDB ParkedLedger with idempotent upserts and CAS leases."""

    def __init__(
        self,
        collection: Any = None,
        *,
        mongo_uri: Optional[str] = None,
        db_name: str = "aegis_runtime",
        collection_name: str = "aegis_parked_batches",
        encryption_key: Optional[str] = None,
        lease_ttl_seconds: int = 60,
        batch_ttl_seconds: int = 86400 * 7,
        worker_id: Optional[str] = None,
        auto_index: bool = True,
    ) -> None:
        if collection is None:
            uri = mongo_uri or os.getenv("AEGIS_MONGO_URI") or os.getenv("AEGIS_STATE_URL")
            if not uri:
                raise ValueError("MongoParkedLedger requires a Mongo collection or mongo_uri.")
            db = create_mongo_database(uri, db_name=db_name)
            collection = db[collection_name]

        self._col = collection
        raw_key = encryption_key if encryption_key is not None else os.getenv("AEGIS_PARK_LEDGER_KEY", "")
        self._aes_key = _derive_aes_key(raw_key)
        self._lease_ttl = max(5, int(lease_ttl_seconds))
        self._batch_ttl = max(60, int(batch_ttl_seconds))
        self._worker_id = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
        if auto_index:
            self.ensure_indexes()

    def ensure_indexes(self) -> None:
        """Create required unique, query, and TTL indexes (idempotent)."""
        if not hasattr(self._col, "create_index"):
            return
        try:
            self._col.create_index("execution_id", unique=True)
            self._col.create_index([("execution_id", 1), ("batch_id", 1)], unique=True)
            self._col.create_index([("state", 1), ("expires_at_dt", 1)])
            self._col.create_index("approval_ids")
            self._col.create_index([("workspace_id", 1), ("project_id", 1), ("session_id", 1)])
            self._col.create_index("ttl_expire_at", expireAfterSeconds=0)
        except Exception:
            logger.debug("MongoParkedLedger.ensure_indexes skipped or partial", exc_info=True)

    def _approval_ids_for(self, batch: ParkedBatch) -> list[str]:
        ids: list[str] = []
        for action in batch.actions:
            if action.approval_id:
                ids.append(action.approval_id)
            for child_id in action.child_approval_ids:
                if child_id:
                    ids.append(child_id)
        return ids

    def _to_doc(self, batch: ParkedBatch) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        exp_dt = _parse_iso_dt(batch.expires_at)
        lease_dt = _parse_iso_dt(batch.lease_until)
        payload = batch.to_dict()
        doc: dict[str, Any] = {
            "workspace_id": batch.workspace_id,
            "project_id": batch.project_id,
            "agent_id": batch.agent_id,
            "execution_id": batch.execution_id,
            "batch_id": batch.batch_id,
            "session_id": batch.session_id,
            "block_kind": batch.block_kind,
            "park_reason": batch.park_reason,
            "state": batch.state,
            "status": batch.state,
            "approval_ids": self._approval_ids_for(batch),
            "created_at": batch.parked_at,
            "expires_at": batch.expires_at,
            "expires_at_dt": exp_dt,
            "resume_attempts": int(batch.resume_attempts or 0),
            "lease_owner": batch.lease_owner,
            "lease_until": batch.lease_until,
            "lease_until_dt": lease_dt,
            "updated_at": now.isoformat(),
            "ttl_expire_at": now + timedelta(seconds=self._batch_ttl),
        }
        if self._aes_key is not None:
            doc["encrypted_payload"] = _encrypt_payload(self._aes_key, payload)
        else:
            doc["batch_data"] = payload
        return doc

    def _from_doc(self, doc: Optional[dict[str, Any]]) -> Optional[ParkedBatch]:
        if not doc:
            return None
        if self._aes_key is not None and doc.get("encrypted_payload"):
            payload = _decrypt_payload(self._aes_key, doc["encrypted_payload"])
        elif isinstance(doc.get("batch_data"), dict):
            payload = dict(doc["batch_data"])
        else:
            payload = dict(doc)
        batch = ParkedBatch.from_dict(payload)
        # Overlay authoritative top-level atomic fields
        if doc.get("state"):
            batch.state = str(doc["state"])
        if "lease_owner" in doc:
            batch.lease_owner = doc.get("lease_owner")
        if "lease_until" in doc:
            batch.lease_until = doc.get("lease_until")
        if "resume_attempts" in doc and doc.get("resume_attempts") is not None:
            batch.resume_attempts = int(doc["resume_attempts"])
        if "resume_error" in doc and doc.get("resume_error") is not None:
            batch.resume_error = doc.get("resume_error")
        if "resumed_at" in doc and doc.get("resumed_at") is not None:
            batch.resumed_at = doc.get("resumed_at")
        return batch

    def save(self, batch: ParkedBatch) -> ParkedBatch:
        """Idempotent upsert by (execution_id, batch_id)."""
        doc = self._to_doc(batch)
        self._col.update_one(
            {"execution_id": batch.execution_id, "batch_id": batch.batch_id},
            {"$set": doc},
            upsert=True,
        )
        return batch

    def put(self, batch: ParkedBatch) -> ParkedBatch:
        return self.save(batch)

    def get(self, execution_id: str) -> Optional[ParkedBatch]:
        doc = self._col.find_one({"execution_id": execution_id})
        return self._from_doc(doc)

    def get_by_approval(self, approval_id: str) -> Optional[ParkedBatch]:
        doc = self._col.find_one({"approval_ids": approval_id})
        return self._from_doc(doc)

    def list_active(self, session_id: Optional[str] = None) -> list[ParkedBatch]:
        query: dict[str, Any] = {"state": {"$nin": sorted(PARKED_TERMINAL_STATES)}}
        if session_id is not None:
            query["session_id"] = session_id
        cursor = self._col.find(query)
        return [b for d in cursor if (b := self._from_doc(d)) is not None]

    def list_due(self, now: Optional[datetime] = None, limit: int = 100) -> list[ParkedBatch]:
        ref = now or datetime.now(timezone.utc)
        query: dict[str, Any] = {
            "state": {"$nin": sorted(PARKED_TERMINAL_STATES)},
            "$or": [
                {"expires_at_dt": {"$lte": ref}},
                {"state": {"$in": [ParkedState.PENDING.value, "PARTIALLY_APPROVED", "APPROVED"]}},
            ],
        }
        cursor = self._col.find(query).limit(max(1, int(limit)))
        return [b for d in cursor if (b := self._from_doc(d)) is not None]

    def list_all(self, session_id: Optional[str] = None) -> list[ParkedBatch]:
        query: dict[str, Any] = {}
        if session_id is not None:
            query["session_id"] = session_id
        cursor = self._col.find(query)
        return [b for d in cursor if (b := self._from_doc(d)) is not None]

    def update_state(
        self,
        execution_id: str,
        new_state: str,
        *,
        resume_error: Optional[str] = None,
    ) -> Optional[ParkedBatch]:
        batch = self.get(execution_id)
        if batch is None:
            return None
        if batch.is_terminal() and batch.state != new_state:
            return batch

        now_iso = _utc_now_iso()
        batch.state = new_state
        if resume_error is not None:
            batch.resume_error = resume_error
        if new_state in PARKED_TERMINAL_STATES and batch.resumed_at is None:
            batch.resumed_at = now_iso
        if new_state in PARKED_TERMINAL_STATES:
            batch.lease_owner = None
            batch.lease_until = None

        doc = self._to_doc(batch)
        # Atomic CAS: do not overwrite an already-terminal batch with a different state
        updated = self._col.find_one_and_update(
            {
                "execution_id": execution_id,
                "$or": [
                    {"state": {"$nin": sorted(PARKED_TERMINAL_STATES)}},
                    {"state": new_state},
                ],
            },
            {"$set": doc},
            return_document=True,
        )
        if updated is None:
            return self.get(execution_id)
        return self._from_doc(updated)

    def update_action(
        self,
        execution_id: str,
        tool_call_id: str,
        **updates: Any,
    ) -> Optional[ParkedAction]:
        batch = self.get(execution_id)
        if batch is None:
            return None
        action = batch.action_by_call_id(tool_call_id)
        if action is None:
            return None
        next_state = updates.get("state")
        if (
            action.state in ACTION_TERMINAL_STATES
            and next_state is not None
            and next_state != action.state
        ):
            return action
        for key, val in updates.items():
            if hasattr(action, key):
                setattr(action, key, val)
        self.save(batch)
        return action

    def claim_for_resume(self, execution_id: str) -> bool:
        return self.claim_lease(execution_id, owner=self._worker_id, ttl_seconds=self._lease_ttl)

    def claim_lease(
        self,
        execution_id: str,
        owner: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
    ) -> bool:
        """Atomically claim a resume lease via MongoDB find_one_and_update CAS."""
        eff_owner = owner or self._worker_id
        eff_ttl = max(5, int(ttl_seconds if ttl_seconds is not None else self._lease_ttl))
        now = datetime.now(timezone.utc)
        lease_until_dt = now + timedelta(seconds=eff_ttl)
        lease_until_iso = lease_until_dt.isoformat()

        # CAS filter: non-terminal AND (not RESUMING OR lease expired OR already owned by us)
        cas_filter = {
            "execution_id": execution_id,
            "state": {"$nin": sorted(PARKED_TERMINAL_STATES)},
            "$or": [
                {"state": {"$ne": ParkedState.RESUMING.value}},
                {"lease_until_dt": None},
                {"lease_until_dt": {"$lte": now}},
                {"lease_owner": eff_owner},
            ],
        }
        updated = self._col.find_one_and_update(
            cas_filter,
            {
                "$set": {
                    "state": ParkedState.RESUMING.value,
                    "status": ParkedState.RESUMING.value,
                    "lease_owner": eff_owner,
                    "lease_until": lease_until_iso,
                    "lease_until_dt": lease_until_dt,
                    "updated_at": now.isoformat(),
                },
                "$inc": {"resume_attempts": 1},
            },
            return_document=True,
        )
        if updated is None:
            return False

        # Keep encrypted_payload/batch_data synchronized if needed
        batch = self._from_doc(updated)
        if batch is not None and self._aes_key is not None:
            self._col.update_one(
                {"execution_id": execution_id, "lease_owner": eff_owner},
                {"$set": {"encrypted_payload": _encrypt_payload(self._aes_key, batch.to_dict())}},
            )
        return True

    def release_lease(self, execution_id: str, owner: Optional[str] = None) -> None:
        query: dict[str, Any] = {"execution_id": execution_id}
        if owner is not None:
            query["lease_owner"] = owner
        self._col.update_one(
            query,
            {"$set": {"lease_owner": None, "lease_until": None, "lease_until_dt": None}},
        )

    def renew_lease(
        self,
        execution_id: str,
        owner: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
    ) -> bool:
        eff_owner = owner or self._worker_id
        eff_ttl = max(5, int(ttl_seconds if ttl_seconds is not None else self._lease_ttl))
        now = datetime.now(timezone.utc)
        lease_until_dt = now + timedelta(seconds=eff_ttl)
        updated = self._col.find_one_and_update(
            {
                "execution_id": execution_id,
                "state": ParkedState.RESUMING.value,
                "lease_owner": eff_owner,
            },
            {
                "$set": {
                    "lease_until": lease_until_dt.isoformat(),
                    "lease_until_dt": lease_until_dt,
                    "updated_at": now.isoformat(),
                }
            },
            return_document=True,
        )
        return updated is not None

    def mark_resumed(
        self, execution_id: str, owner: Optional[str] = None
    ) -> Optional[ParkedBatch]:
        return self.update_state(execution_id, ParkedState.RESUMED.value)

    def mark_expired(
        self, execution_id: str, reason: Optional[str] = None
    ) -> Optional[ParkedBatch]:
        batch = self.get(execution_id)
        if batch is None:
            return None
        if batch.is_terminal():
            return batch
        for action in batch.actions:
            if action.state == "PENDING_APPROVAL":
                action.state = "EXPIRED"
        self.save(batch)
        return self.update_state(
            execution_id,
            ParkedState.EXPIRED.value,
            resume_error=reason or "Parked approval batch expired before human decision.",
        )
