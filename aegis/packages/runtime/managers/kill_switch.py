import logging
import asyncio
from typing import List, Callable, Optional, Set, Dict
from ..events.bus import RuntimeEventBus
from ..events.models import KillSwitchActivated, ExecutionCancelled

logger = logging.getLogger(__name__)


class KillSwitchManager:
    """
    Runtime Controller capable of abruptly halting execution.
    Supports global emergency shutdown as well as per-session kill switches
    triggered manually (agent.kill()), by budget guards, or by scope violations.
    """
    def __init__(self, event_bus: RuntimeEventBus):
        self.event_bus = event_bus
        self._activated = False
        self._killed_sessions: Set[str] = set()
        self._reasons: Dict[str, str] = {}
        self._cancellation_callbacks: List[Callable[[], None]] = []

        self.event_bus.subscribe(KillSwitchActivated, self._on_kill_switch)

    def register_cancellable(self, callback: Callable[[], None]) -> None:
        """Register a callback (like task.cancel()) to be invoked upon kill switch activation."""
        if callback not in self._cancellation_callbacks:
            self._cancellation_callbacks.append(callback)

    def unregister_cancellable(self, callback: Callable[[], None]) -> None:
        """Unregister a previously registered cancellation callback."""
        try:
            self._cancellation_callbacks.remove(callback)
        except ValueError:
            pass

    async def trigger(
        self,
        source: str = "Manual",
        reason: str = "Emergency halt",
        session_id: Optional[str] = None,
        global_kill: bool = False,
    ) -> None:
        """Explicitly activate the kill switch (globally or for a session) and emit event."""
        meta = {"session_id": session_id, "global": global_kill} if session_id else {"global": True}
        await self.event_bus.publish(KillSwitchActivated(
            source=source,
            reason=reason,
            metadata=meta,
        ))

    async def _on_kill_switch(self, event: KillSwitchActivated) -> None:
        """Handle kill switch activation."""
        meta = getattr(event, "metadata", {}) or {}
        session_id = meta.get("session_id")
        is_global = bool(meta.get("global", session_id is None))

        if session_id and not is_global:
            already_killed = session_id in self._killed_sessions
            self._killed_sessions.add(session_id)
            self._reasons[session_id] = event.reason
            if already_killed and self._activated:
                return
        else:
            if self._activated:
                return
            self._activated = True
            self._reasons["__global__"] = event.reason

        logger.critical(
            "[KillSwitch] ACTIVATED! Source: %s, Reason: %s, Session: %s",
            event.source,
            event.reason,
            session_id or "GLOBAL",
        )

        # Invoke registered cancellation callbacks (e.g., asyncio.Task.cancel)
        for callback in list(self._cancellation_callbacks):
            try:
                callback()
            except Exception as e:
                logger.error(f"[KillSwitch] Error during cancellation callback: {e}")

        await self.event_bus.publish(ExecutionCancelled(reason=event.reason))

    def is_activated(self, session_id: Optional[str] = None) -> bool:
        if self._activated:
            return True
        if session_id and session_id in self._killed_sessions:
            return True
        return False

    def kill_reason(self, session_id: Optional[str] = None) -> Optional[str]:
        if session_id and session_id in self._reasons:
            return self._reasons[session_id]
        return self._reasons.get("__global__")

    def reset(self, session_id: Optional[str] = None) -> None:
        if session_id:
            self._killed_sessions.discard(session_id)
            self._reasons.pop(session_id, None)
        else:
            self._activated = False
            self._killed_sessions.clear()
            self._reasons.clear()
