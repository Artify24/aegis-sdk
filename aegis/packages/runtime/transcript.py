"""Committed session transcript isolating completed turns from parked runs."""

from __future__ import annotations

import threading
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage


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
        self._sessions: dict[str, list[BaseMessage]] = {}

    def get_messages(self, session_id: str) -> list[BaseMessage]:
        """Return a shallow copy of committed turns for ``session_id``."""
        with self._lock:
            return list(self._sessions.get(session_id, ()))

    def commit_turn(self, session_id: str, prompt: str, response_text: Any) -> None:
        """Append a completed user/assistant pair cleanly without dangling tool calls."""
        if not session_id or not prompt:
            return
        reply_str = "" if response_text is None else str(response_text)
        turn = [
            HumanMessage(content=str(prompt)),
            AIMessage(content=reply_str),
        ]
        with self._lock:
            buf = self._sessions.setdefault(session_id, [])
            buf.extend(turn)
            if len(buf) > self._max_messages:
                del buf[: len(buf) - self._max_messages]

    def clear(self, session_id: str | None = None) -> None:
        """Clear committed history for one session or all sessions."""
        with self._lock:
            if session_id is None:
                self._sessions.clear()
            else:
                self._sessions.pop(session_id, None)
