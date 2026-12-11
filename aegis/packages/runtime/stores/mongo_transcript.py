"""MongoDB-backed durable SessionTranscript with monotonic sequence and TTL."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
import threading
from typing import Any, Optional

from langchain_core.messages import BaseMessage

from ..transcript import TranscriptEvent, _utc_now_iso
from .mongo_parked_ledger import create_mongo_database

logger = logging.getLogger("aegis.runtime.stores.mongo_transcript")


class MongoSessionTranscript:
    """Durable MongoDB transcript/event store namespaced by tenant/agent/session."""

    def __init__(
        self,
        collection: Any = None,
        *,
        mongo_uri: Optional[str] = None,
        db_name: str = "aegis_runtime",
        collection_name: str = "aegis_transcript_events",
        workspace_id: str = "",
        project_id: str = "",
        agent_id: str = "",
        max_messages_per_session: int = 100,
        session_ttl_seconds: int = 86400 * 7,
        auto_index: bool = True,
    ) -> None:
        if collection is None:
            uri = mongo_uri or os.getenv("AEGIS_MONGO_URI") or os.getenv("AEGIS_STATE_URL")
            if not uri:
                raise ValueError("MongoSessionTranscript requires a Mongo collection or mongo_uri.")
            db = create_mongo_database(uri, db_name=db_name)
            collection = db[collection_name]

        self._col = collection
        self._workspace_id = workspace_id
        self._project_id = project_id
        self._agent_id = agent_id
        self._max_messages = max(2, int(max_messages_per_session))
        self._ttl_seconds = max(60, int(session_ttl_seconds))
        self._lock = threading.RLock()
        if auto_index:
            self.ensure_indexes()

    def ensure_indexes(self) -> None:
        if not hasattr(self._col, "create_index"):
            return
        try:
            self._col.create_index(
                [("workspace_id", 1), ("project_id", 1), ("agent_id", 1), ("session_id", 1), ("seq", 1)],
                unique=True,
            )
            self._col.create_index("execution_id")
            self._col.create_index("expires_at_dt", expireAfterSeconds=0)
        except Exception:
            logger.debug("MongoSessionTranscript.ensure_indexes skipped or partial", exc_info=True)

    def _scope_filter(self, session_id: str) -> dict[str, Any]:
        return {
            "workspace_id": self._workspace_id,
            "project_id": self._project_id,
            "agent_id": self._agent_id,
            "session_id": session_id,
        }

    def append_event(self, event: TranscriptEvent) -> TranscriptEvent:
        if not event.workspace_id:
            event.workspace_id = self._workspace_id
        if not event.project_id:
            event.project_id = self._project_id
        if not event.agent_id:
            event.agent_id = self._agent_id
        if not event.timestamp:
            event.timestamp = _utc_now_iso()

        now = datetime.now(timezone.utc)
        expires_at_dt = now + timedelta(seconds=self._ttl_seconds)

        with self._lock:
            scope = {
                "workspace_id": event.workspace_id,
                "project_id": event.project_id,
                "agent_id": event.agent_id,
                "session_id": event.session_id,
            }
            # Determine next monotonic seq safely
            latest = list(self._col.find(scope).sort("seq", -1).limit(1))
            next_seq = (int(latest[0].get("seq", 0)) if latest else 0) + 1
            if event.seq and event.seq > next_seq:
                next_seq = event.seq
            event.seq = next_seq

            doc = event.to_dict()
            doc["expires_at_dt"] = expires_at_dt
            self._col.insert_one(doc)
            return event

    def load_by_session(
        self, session_id: str, limit: Optional[int] = None
    ) -> list[TranscriptEvent]:
        eff_limit = int(limit) if limit is not None and limit > 0 else self._max_messages
        cursor = self._col.find(self._scope_filter(session_id)).sort("seq", 1)
        items = [TranscriptEvent.from_dict(d) for d in cursor]
        if len(items) > eff_limit:
            return items[-eff_limit:]
        return items

    def load_by_execution(self, execution_id: str) -> list[TranscriptEvent]:
        if not execution_id:
            return []
        cursor = self._col.find({"execution_id": execution_id}).sort("seq", 1)
        return [TranscriptEvent.from_dict(d) for d in cursor]

    def get_messages(self, session_id: str) -> list[BaseMessage]:
        return [ev.to_message() for ev in self.load_by_session(session_id)]

    def commit_turn(
        self,
        session_id: str,
        prompt: str,
        response_text: Any,
        *,
        execution_id: str = "",
    ) -> None:
        if not session_id or not prompt:
            return
        reply_str = "" if response_text is None else str(response_text)
        self.append_event(
            TranscriptEvent(
                session_id=session_id,
                execution_id=execution_id,
                role="human",
                content=str(prompt),
                workspace_id=self._workspace_id,
                project_id=self._project_id,
                agent_id=self._agent_id,
            )
        )
        self.append_event(
            TranscriptEvent(
                session_id=session_id,
                execution_id=execution_id,
                role="ai",
                content=reply_str,
                workspace_id=self._workspace_id,
                project_id=self._project_id,
                agent_id=self._agent_id,
            )
        )

    def clear(self, session_id: str | None = None) -> None:
        if session_id is None:
            self._col.delete_many(
                {
                    "workspace_id": self._workspace_id,
                    "project_id": self._project_id,
                    "agent_id": self._agent_id,
                }
            )
        else:
            self._col.delete_many(self._scope_filter(session_id))
