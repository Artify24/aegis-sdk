"""MongoDB-backed LangGraph BaseCheckpointSaver with tenant namespacing, TTL, and size limits."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
import secrets
from typing import Any, Iterator, Optional, Sequence

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    WRITES_IDX_MAP,
    get_checkpoint_id,
    get_checkpoint_metadata,
)

from .mongo_parked_ledger import create_mongo_database

logger = logging.getLogger("aegis.runtime.stores.mongo_checkpointer")


def build_namespaced_thread_id(
    thread_id: str,
    *,
    workspace_id: str = "",
    project_id: str = "",
    agent_id: str = "",
    session_id: str = "",
) -> str:
    """Namespace a LangGraph thread_id by tenant/project/agent/session to prevent collisions."""
    parts = [workspace_id, project_id, agent_id, session_id]
    if not any(parts):
        return thread_id
    prefix = ":".join(p or "_" for p in parts)
    if thread_id.startswith(f"{prefix}:"):
        return thread_id
    return f"{prefix}:{thread_id}"


def _derive_aes_key(raw_key: Optional[str]) -> Optional[bytes]:
    cleaned = str(raw_key or "").strip()
    if not cleaned:
        return None
    return hashlib.sha256(cleaned.encode("utf-8")).digest()


class MongoCheckpointSaver(BaseCheckpointSaver[str]):
    """LangGraph BaseCheckpointSaver backed by MongoDB with TTL and size limits."""

    _AAD = b"aegis-mongo-checkpoint-v1"

    def __init__(
        self,
        db: Any = None,
        *,
        mongo_uri: Optional[str] = None,
        db_name: str = "aegis_runtime",
        checkpoints_collection: str = "aegis_checkpoints",
        blobs_collection: str = "aegis_checkpoint_blobs",
        writes_collection: str = "aegis_checkpoint_writes",
        ttl_seconds: int = 86400 * 7,
        max_checkpoint_bytes: int = 4 * 1024 * 1024,
        encryption_key: Optional[str] = None,
        workspace_id: str = "",
        project_id: str = "",
        agent_id: str = "",
        auto_index: bool = True,
    ) -> None:
        super().__init__()
        if db is None:
            uri = mongo_uri or os.getenv("AEGIS_MONGO_URI") or os.getenv("AEGIS_STATE_URL")
            if not uri:
                raise ValueError("MongoCheckpointSaver requires a Mongo db or mongo_uri.")
            db = create_mongo_database(uri, db_name=db_name)

        self._ckpts = db[checkpoints_collection]
        self._blobs = db[blobs_collection]
        self._writes = db[writes_collection]
        self._ttl = max(60, int(ttl_seconds))
        self._max_bytes = max(1024, int(max_checkpoint_bytes))
        raw_key = encryption_key if encryption_key is not None else os.getenv("AEGIS_PARK_LEDGER_KEY", "")
        self._aes_key = _derive_aes_key(raw_key)
        self._workspace_id = workspace_id
        self._project_id = project_id
        self._agent_id = agent_id
        if auto_index:
            self.ensure_indexes()

    def ensure_indexes(self) -> None:
        for col, specs in (
            (
                self._ckpts,
                [
                    ([("thread_id", 1), ("checkpoint_ns", 1), ("checkpoint_id", 1)], {"unique": True}),
                    ("expires_at_dt", {"expireAfterSeconds": 0}),
                ],
            ),
            (
                self._blobs,
                [
                    ([("thread_id", 1), ("checkpoint_ns", 1), ("channel", 1), ("version", 1)], {"unique": True}),
                    ("expires_at_dt", {"expireAfterSeconds": 0}),
                ],
            ),
            (
                self._writes,
                [
                    ([("thread_id", 1), ("checkpoint_ns", 1), ("checkpoint_id", 1), ("task_id", 1), ("idx", 1)], {"unique": True}),
                    ("expires_at_dt", {"expireAfterSeconds": 0}),
                ],
            ),
        ):
            if not hasattr(col, "create_index"):
                continue
            for keys, kwargs in specs:
                try:
                    col.create_index(keys, **kwargs)
                except Exception:
                    logger.debug("MongoCheckpointSaver.ensure_indexes partial", exc_info=True)

    def _ns_thread_id(self, thread_id: str) -> str:
        return build_namespaced_thread_id(
            thread_id,
            workspace_id=self._workspace_id,
            project_id=self._project_id,
            agent_id=self._agent_id,
        )

    def _protect(self, raw: bytes) -> str:
        if len(raw) > self._max_bytes:
            raise ValueError(
                f"Checkpoint payload size ({len(raw)} bytes) exceeds max_checkpoint_bytes ({self._max_bytes})."
            )
        if self._aes_key is None:
            return base64.b64encode(raw).decode("ascii")
        nonce = secrets.token_bytes(12)
        ct = AESGCM(self._aes_key).encrypt(nonce, raw, self._AAD)
        return base64.b64encode(nonce + ct).decode("ascii")

    def _unprotect(self, b64_str: str) -> bytes:
        raw = base64.b64decode(b64_str.encode("ascii"))
        if self._aes_key is None:
            return raw
        nonce, ct = raw[:12], raw[12:]
        return AESGCM(self._aes_key).decrypt(nonce, ct, self._AAD)

    def _load_blobs(
        self, eff_thread_id: str, checkpoint_ns: str, versions: ChannelVersions
    ) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for k, v in versions.items():
            doc = self._blobs.find_one(
                {
                    "thread_id": eff_thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "channel": k,
                    "version": str(v),
                }
            )
            if not doc:
                continue
            rec = json.loads(self._unprotect(doc["payload"]).decode("utf-8"))
            tag, b64_payload = rec["t"], rec["v"]
            if tag != "empty":
                values[k] = self.serde.loads_typed((tag, base64.b64decode(b64_payload)))
        return values

    def _load_writes(
        self, eff_thread_id: str, checkpoint_ns: str, checkpoint_id: str
    ) -> list[tuple[str, str, Any]]:
        cursor = self._writes.find(
            {
                "thread_id": eff_thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
            }
        ).sort("idx", 1)
        out: list[tuple[str, str, Any]] = []
        for doc in cursor:
            rec = json.loads(self._unprotect(doc["payload"]).decode("utf-8"))
            val = self.serde.loads_typed((rec["t"], base64.b64decode(rec["v"])))
            out.append((rec["task_id"], rec["channel"], val))
        return out

    def _tuple_from_doc(
        self, raw_thread_id: str, eff_thread_id: str, doc: dict[str, Any]
    ) -> CheckpointTuple:
        rec = json.loads(self._unprotect(doc["payload"]).decode("utf-8"))
        checkpoint_: Checkpoint = self.serde.loads_typed(
            (rec["ckpt_t"], base64.b64decode(rec["ckpt_v"]))
        )
        metadata: CheckpointMetadata = self.serde.loads_typed(
            (rec["meta_t"], base64.b64decode(rec["meta_v"]))
        )
        checkpoint_ns = doc["checkpoint_ns"]
        checkpoint_id = doc["checkpoint_id"]
        parent_id = doc.get("parent_id")
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": raw_thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": checkpoint_id,
                }
            },
            checkpoint={
                **checkpoint_,
                "channel_values": self._load_blobs(
                    eff_thread_id, checkpoint_ns, checkpoint_["channel_versions"]
                ),
            },
            metadata=metadata,
            pending_writes=self._load_writes(eff_thread_id, checkpoint_ns, checkpoint_id),
            parent_config=(
                {
                    "configurable": {
                        "thread_id": raw_thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": parent_id,
                    }
                }
                if parent_id
                else None
            ),
        )

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        raw_thread_id = str(config["configurable"]["thread_id"])
        eff_thread_id = self._ns_thread_id(raw_thread_id)
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        parent_id = config["configurable"].get("checkpoint_id")

        c = checkpoint.copy()
        values: dict[str, Any] = c.pop("channel_values", {})  # type: ignore[misc]
        exp_dt = datetime.now(timezone.utc) + timedelta(seconds=self._ttl)

        for k, v in new_versions.items():
            if k in values:
                tag, raw_val = self.serde.dumps_typed(values[k])
                b64_val = base64.b64encode(raw_val).decode("ascii")
            else:
                tag, b64_val = "empty", ""
            blob_payload = self._protect(json.dumps({"t": tag, "v": b64_val}).encode("utf-8"))
            self._blobs.update_one(
                {
                    "thread_id": eff_thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "channel": k,
                    "version": str(v),
                },
                {
                    "$set": {
                        "payload": blob_payload,
                        "expires_at_dt": exp_dt,
                    }
                },
                upsert=True,
            )

        ckpt_t, ckpt_raw = self.serde.dumps_typed(c)
        meta_obj = get_checkpoint_metadata(config, metadata)
        meta_t, meta_raw = self.serde.dumps_typed(meta_obj)
        rec = {
            "ckpt_t": ckpt_t,
            "ckpt_v": base64.b64encode(ckpt_raw).decode("ascii"),
            "meta_t": meta_t,
            "meta_v": base64.b64encode(meta_raw).decode("ascii"),
        }
        protected = self._protect(json.dumps(rec).encode("utf-8"))
        ckpt_id = str(checkpoint["id"])
        self._ckpts.update_one(
            {
                "thread_id": eff_thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": ckpt_id,
            },
            {
                "$set": {
                    "parent_id": parent_id,
                    "metadata": dict(meta_obj) if isinstance(meta_obj, dict) else {},
                    "payload": protected,
                    "expires_at_dt": exp_dt,
                }
            },
            upsert=True,
        )
        return {
            "configurable": {
                "thread_id": raw_thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": ckpt_id,
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        raw_thread_id = str(config["configurable"]["thread_id"])
        eff_thread_id = self._ns_thread_id(raw_thread_id)
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        checkpoint_id = str(config["configurable"]["checkpoint_id"])
        exp_dt = datetime.now(timezone.utc) + timedelta(seconds=self._ttl)

        for idx, (channel, value) in enumerate(writes):
            mapped_idx = WRITES_IDX_MAP.get(channel, idx)
            tag, raw_val = self.serde.dumps_typed(value)
            rec = {
                "task_id": task_id,
                "channel": channel,
                "t": tag,
                "v": base64.b64encode(raw_val).decode("ascii"),
            }
            protected = self._protect(json.dumps(rec).encode("utf-8"))
            query = {
                "thread_id": eff_thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
                "task_id": task_id,
                "idx": mapped_idx,
            }
            if mapped_idx >= 0:
                self._writes.update_one(
                    query,
                    {"$setOnInsert": {"payload": protected, "expires_at_dt": exp_dt}},
                    upsert=True,
                )
            else:
                self._writes.update_one(
                    query,
                    {"$set": {"payload": protected, "expires_at_dt": exp_dt}},
                    upsert=True,
                )

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        raw_thread_id = str(config["configurable"]["thread_id"])
        eff_thread_id = self._ns_thread_id(raw_thread_id)
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        ckpt_id = get_checkpoint_id(config)
        if ckpt_id:
            doc = self._ckpts.find_one(
                {
                    "thread_id": eff_thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": ckpt_id,
                }
            )
            if not doc:
                return None
            return self._tuple_from_doc(raw_thread_id, eff_thread_id, doc)

        docs = list(
            self._ckpts.find(
                {"thread_id": eff_thread_id, "checkpoint_ns": checkpoint_ns}
            )
            .sort("checkpoint_id", -1)
            .limit(1)
        )
        if not docs:
            return None
        return self._tuple_from_doc(raw_thread_id, eff_thread_id, docs[0])

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if config is None:
            return
        raw_thread_id = str(config["configurable"]["thread_id"])
        eff_thread_id = self._ns_thread_id(raw_thread_id)
        ns_filter = config["configurable"].get("checkpoint_ns")
        query: dict[str, Any] = {"thread_id": eff_thread_id}
        if ns_filter is not None:
            query["checkpoint_ns"] = str(ns_filter)
        before_id = get_checkpoint_id(before) if before else None
        if before_id:
            query["checkpoint_id"] = {"$lt": before_id}

        cursor = self._ckpts.find(query).sort("checkpoint_id", -1)
        count = 0
        for doc in cursor:
            tup = self._tuple_from_doc(raw_thread_id, eff_thread_id, doc)
            if filter and not all((tup.metadata or {}).get(k) == v for k, v in filter.items()):
                continue
            yield tup
            count += 1
            if limit is not None and count >= limit:
                return

    def delete_thread(self, thread_id: str) -> None:
        eff_thread_id = self._ns_thread_id(thread_id)
        self._ckpts.delete_many({"thread_id": eff_thread_id})
        self._blobs.delete_many({"thread_id": eff_thread_id})
        self._writes.delete_many({"thread_id": eff_thread_id})

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ):
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)
