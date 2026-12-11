"""Committed session transcript isolating completed turns from parked runs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import threading
from typing import Any, Optional, Protocol

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class TranscriptEvent:
    """Single durable transcript event with monotonic sequence and tenant metadata."""

    session_id: str
    role: str
    content: str
    seq: int = 0
    execution_id: str = ""
    timestamp: str = field(default_factory=_utc_now_iso)
    workspace_id: str = ""
    project_id: str = ""
    agent_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_message(self) -> BaseMessage:
        if self.role == "human":
            return HumanMessage(content=self.content)
        return AIMessage(content=self.content)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "execution_id": self.execution_id,
            "seq": self.seq,
            "role": self.role,
            "content": self.content,
            "timestamp": self.timestamp,
            "workspace_id": self.workspace_id,
            "project_id": self.project_id,
            "agent_id": self.agent_id,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TranscriptEvent":
        return cls(
            session_id=str(data.get("session_id") or ""),
            execution_id=str(data.get("execution_id") or ""),
            seq=int(data.get("seq") or 0),
            role=str(data.get("role") or "ai"),
            content=str(data.get("content") or ""),
            timestamp=str(data.get("timestamp") or _utc_now_iso()),
            workspace_id=str(data.get("workspace_id") or ""),
            project_id=str(data.get("project_id") or ""),
            agent_id=str(data.get("agent_id") or ""),
            metadata=dict(data.get("metadata") or {}),
        )


class TranscriptStore(Protocol):
    """Durable transcript/event store interface."""

    def append_event(self, event: TranscriptEvent) -> TranscriptEvent: ...
    def load_by_session(self, session_id: str, limit: Optional[int] = None) -> list[TranscriptEvent]: ...
    def load_by_execution(self, execution_id: str) -> list[TranscriptEvent]: ...
    def get_messages(self, session_id: str) -> list[BaseMessage]: ...
    def commit_turn(
        self,
        session_id: str,
        prompt: str,
        response_text: Any,
        *,
        execution_id: str = "",
    ) -> None: ...
    def clear(self, session_id: str | None = None) -> None: ...


class SessionTranscript:
    """Thread-safe store of committed user/assistant turns per logical session_id.

    Parked, cancelled, denied, or in-flight runs execute on isolated LangGraph
    thread ids and never write uncommitted tool-call messages here. Only when
    an execution completes (either synchronously or via ResumeWorker) are its
    final prompt and assistant reply committed.
    """

    def __init__(self, max_messages_per_session: int = 100) -> None:
        self._lock = threading.RLock()
        self._max_messages = max(2, int(max_messages_per_session))
        self._sessions: dict[str, list[TranscriptEvent]] = {}
        self._seq_counters: dict[str, int] = {}

    def append_event(self, event: TranscriptEvent) -> TranscriptEvent:
        with self._lock:
            next_seq = self._seq_counters.get(event.session_id, 0) + 1
            self._seq_counters[event.session_id] = next_seq
            event.seq = next_seq
            if not event.timestamp:
                event.timestamp = _utc_now_iso()
            buf = self._sessions.setdefault(event.session_id, [])
            buf.append(event)
            if len(buf) > self._max_messages:
                del buf[: len(buf) - self._max_messages]
            return event

    def load_by_session(
        self, session_id: str, limit: Optional[int] = None
    ) -> list[TranscriptEvent]:
        with self._lock:
            items = list(self._sessions.get(session_id, ()))
            if limit is not None and limit > 0:
                return items[-limit:]
            return items

    def load_by_execution(self, execution_id: str) -> list[TranscriptEvent]:
        if not execution_id:
            return []
        with self._lock:
            out: list[TranscriptEvent] = []
            for buf in self._sessions.values():
                for ev in buf:
                    if ev.execution_id == execution_id:
                        out.append(ev)
            out.sort(key=lambda e: e.seq)
            return out

    def get_messages(self, session_id: str) -> list[BaseMessage]:
        """Return a shallow copy of committed turns for ``session_id``."""
        with self._lock:
            return [ev.to_message() for ev in self._sessions.get(session_id, ())]

    def commit_turn(
        self,
        session_id: str,
        prompt: str,
        response_text: Any,
        *,
        execution_id: str = "",
    ) -> None:
        """Append a completed user/assistant pair cleanly without dangling tool calls."""
        if not session_id or not prompt:
            return
        reply_str = "" if response_text is None else str(response_text)
        with self._lock:
            self.append_event(
                TranscriptEvent(
                    session_id=session_id,
                    execution_id=execution_id,
                    role="human",
                    content=str(prompt),
                )
            )
            self.append_event(
                TranscriptEvent(
                    session_id=session_id,
                    execution_id=execution_id,
                    role="ai",
                    content=reply_str,
                )
            )

    def clear(self, session_id: str | None = None) -> None:
        """Clear committed history for one session or all sessions."""
        with self._lock:
            if session_id is None:
                self._sessions.clear()
                self._seq_counters.clear()
            else:
                self._sessions.pop(session_id, None)
                self._seq_counters.pop(session_id, None)
