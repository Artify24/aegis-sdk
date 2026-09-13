"""
Session budget & rate enforcement.

Tracks per-session resource consumption (tool calls and LLM tokens) across
executions and fails closed when a limit is exceeded:

  - exceeded BEFORE an execution starts  -> the whole run is denied.
  - exceeded BEFORE a tool call executes -> that call is killed and the
    session is flagged via KillSwitchActivated(source="Budget").

Limits come from AegisConfig (builder: ``.with_budget(...)``); zero/unset
limits disable the corresponding check entirely.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional

logger = logging.getLogger("aegis.runtime.budget")


@dataclass
class SessionUsage:
    tool_calls: int = 0
    total_tokens: int = 0
    executions: int = 0
    window_start: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)


@dataclass
class BudgetLimits:
    """None = unlimited for that dimension."""
    max_tool_calls: Optional[int] = None
    max_total_tokens: Optional[int] = None
    max_executions: Optional[int] = None
    # Sliding window for rate-style limits; 0/None = lifetime counters.
    window_seconds: float = 0.0


class BudgetExceededError(Exception):
    """Raised when a session exceeds its configured budget."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class BudgetManager:
    """
    Thread-safe per-session usage ledger. Sessions are keyed by correlation id
    so multi-turn conversations share one budget.
    """

    def __init__(self, limits: Optional[BudgetLimits] = None):
        self.limits = limits or BudgetLimits()
        self._lock = threading.RLock()
        self._sessions: Dict[str, SessionUsage] = {}

    # ------------------------------------------------------------------ #
    # Reading
    # ------------------------------------------------------------------ #

    def _usage(self, session_id: str) -> SessionUsage:
        now = time.time()
        usage = self._sessions.get(session_id)
        if usage is None:
            usage = SessionUsage()
            self._sessions[session_id] = usage
            return usage
        if self.limits.window_seconds > 0 and \
                now - usage.window_start > self.limits.window_seconds:
            # Window rolled over: start a fresh measurement period.
            usage.tool_calls = 0
            usage.total_tokens = 0
            usage.executions = 0
            usage.window_start = now
        return usage

    def violation_for(self, session_id: str) -> Optional[str]:
        """Pre-work gate: deny when the session is AT or OVER any ceiling."""
        limits = self.limits
        if limits.max_tool_calls is None and limits.max_total_tokens is None and limits.max_executions is None:
            return None
        with self._lock:
            u = self._usage(session_id)
            if limits.max_tool_calls is not None and u.tool_calls >= limits.max_tool_calls:
                return (f"Session '{session_id}' exceeded max tool calls "
                        f"({u.tool_calls}/{limits.max_tool_calls}).")
            if limits.max_total_tokens is not None and u.total_tokens >= limits.max_total_tokens:
                return (f"Session '{session_id}' exceeded token budget "
                        f"({u.total_tokens}/{limits.max_total_tokens}).")
            if limits.max_executions is not None and u.executions >= limits.max_executions:
                return (f"Session '{session_id}' exceeded execution budget "
                        f"({u.executions}/{limits.max_executions}).")
        return None

    def _crossed_reason(self, session_id: str) -> Optional[str]:
        """Post-reservation check: flag only when THIS reservation crossed."""
        limits = self.limits
        if limits.max_tool_calls is None and limits.max_total_tokens is None and limits.max_executions is None:
            return None
        with self._lock:
            u = self._usage(session_id)
            if limits.max_tool_calls is not None and u.tool_calls > limits.max_tool_calls:
                return (f"Session '{session_id}' exceeded max tool calls "
                        f"({u.tool_calls}/{limits.max_tool_calls}).")
            if limits.max_total_tokens is not None and u.total_tokens > limits.max_total_tokens:
                return (f"Session '{session_id}' exceeded token budget "
                        f"({u.total_tokens}/{limits.max_total_tokens}).")
            if limits.max_executions is not None and u.executions > limits.max_executions:
                return (f"Session '{session_id}' exceeded execution budget "
                        f"({u.executions}/{limits.max_executions}).")
        return None

    # ------------------------------------------------------------------ #
    # Consuming
    # ------------------------------------------------------------------ #

    def reserve_execution(self, session_id: str) -> Optional[str]:
        """Record one agent execution; returns violation reason if now over."""
        with self._lock:
            u = self._usage(session_id)
            u.executions += 1
            u.last_seen = time.time()
        return self._crossed_reason(session_id)

    def reserve_tool_call(self, session_id: str) -> Optional[str]:
        """Reserve one tool-call slot; returns violation reason if now over."""
        with self._lock:
            u = self._usage(session_id)
            u.tool_calls += 1
            u.last_seen = time.time()
        return self._crossed_reason(session_id)

    def add_tokens(self, session_id: str, tokens: int) -> Optional[str]:
        """Accumulate token usage for a session."""
        if tokens <= 0:
            return None
        with self._lock:
            u = self._usage(session_id)
            u.total_tokens += tokens
            u.last_seen = time.time()
        return self._crossed_reason(session_id)

    def reset(self, session_id: Optional[str] = None) -> None:
        """Clear usage for one session or all sessions."""
        with self._lock:
            if session_id is None:
                self._sessions.clear()
            else:
                self._sessions.pop(session_id, None)
