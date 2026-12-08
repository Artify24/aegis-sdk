import asyncio
import json
import logging
import threading
from typing import Any, Callable, Dict, List, Optional, Set
from ..events.bus import RuntimeEventBus
from ..events.models import ExecutionCancelled, KillSwitchActivated

logger = logging.getLogger(__name__)


class KillSwitchManager:
    """
    Runtime Controller capable of abruptly halting execution.
    Supports global emergency shutdown as well as per-session kill switches
    triggered manually (agent.kill()), by budget guards, or by scope violations.
    When configured with a shared Redis client, kill state and cancellation signals
    propagate across pods.
    """

    def __init__(
        self,
        event_bus: RuntimeEventBus,
        *,
        redis_client: Any = None,
        key_prefix: str = "aegis:kill",
        kill_ttl_seconds: int = 86400 * 7,
    ):
        self.event_bus = event_bus
        self._redis = redis_client
        self._prefix = key_prefix.rstrip(":")
        self._kill_ttl = max(60, int(kill_ttl_seconds))
        self._activated = False
        self._killed_sessions: Set[str] = set()
        self._reasons: Dict[str, str] = {}
        self._cancellation_callbacks: List[Callable[[], None]] = []
        self._session_cancellables: Dict[Optional[str], List[Callable[[], None]]] = {}
        self._listener_stop = threading.Event()
        self._listener_thread: Optional[threading.Thread] = None

        self.event_bus.subscribe(KillSwitchActivated, self._on_kill_switch)

    def set_distributed_client(self, redis_client: Any, *, key_prefix: str = "aegis:kill") -> None:
        self._redis = redis_client
        self._prefix = key_prefix.rstrip(":")

    def _global_key(self) -> str:
        return f"{self._prefix}:global"

    def _session_key(self, session_id: str) -> str:
        return f"{self._prefix}:session:{session_id}"

    def _channel(self) -> str:
        return f"{self._prefix}:events"

    def start_listener(self) -> None:
        """Start background Pub/Sub listener on *redis_client* if supported."""
        if self._redis is None or not hasattr(self._redis, "pubsub"):
            return
        if self._listener_thread is not None and self._listener_thread.is_alive():
            return
        self._listener_stop.clear()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        def _worker() -> None:
            pubsub = None
            try:
                pubsub = self._redis.pubsub()
                pubsub.subscribe(self._channel())
                while not self._listener_stop.is_set():
                    msg = pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
                    if not msg or msg.get("type") != "message":
                        continue
                    try:
                        raw = msg.get("data")
                        if isinstance(raw, (bytes, bytearray)):
                            raw = raw.decode("utf-8")
                        payload = json.loads(raw)
                        ev = KillSwitchActivated(
                            source=str(payload.get("source") or "Distributed"),
                            reason=str(payload.get("reason") or "Distributed kill switch"),
                            metadata={
                                "session_id": payload.get("session_id"),
                                "global": bool(payload.get("global", False)),
                                "_from_pubsub": True,
                            },
                        )
                        if loop is not None and not loop.is_closed():
                            asyncio.run_coroutine_threadsafe(self._on_kill_switch(ev), loop)
                    except Exception:
                        continue
            except Exception:
                logger.debug("Distributed KillSwitch listener exited", exc_info=True)
            finally:
                if pubsub is not None:
                    try:
                        pubsub.close()
                    except Exception:
                        pass

        self._listener_thread = threading.Thread(
            target=_worker, daemon=True, name="aegis-killswitch-sub"
        )
        self._listener_thread.start()

    def stop_listener(self) -> None:
        self._listener_stop.set()

    def register_cancellable(self, callback: Callable[[], None], session_id: Optional[str] = None) -> None:
        """Register a callback (like task.cancel()) scoped to ``session_id`` when provided."""
        bucket = self._session_cancellables.setdefault(session_id, [])
        if callback not in bucket:
            bucket.append(callback)
        if session_id is None and callback not in self._cancellation_callbacks:
            self._cancellation_callbacks.append(callback)

    def unregister_cancellable(self, callback: Callable[[], None], session_id: Optional[str] = None) -> None:
        """Unregister a previously registered cancellation callback."""
        if session_id in self._session_cancellables:
            bucket = self._session_cancellables[session_id]
            try:
                bucket.remove(callback)
            except ValueError:
                pass
            if not bucket:
                self._session_cancellables.pop(session_id, None)
        elif session_id is None:
            for sid in list(self._session_cancellables.keys()):
                bucket = self._session_cancellables[sid]
                if callback in bucket:
                    bucket.remove(callback)
                if not bucket:
                    self._session_cancellables.pop(sid, None)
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
        if self._redis is not None:
            try:
                is_global = bool(meta.get("global", session_id is None))
                if is_global or not session_id:
                    self._redis.set(self._global_key(), reason.encode("utf-8"), ex=self._kill_ttl)
                else:
                    self._redis.set(self._session_key(session_id), reason.encode("utf-8"), ex=self._kill_ttl)
                if hasattr(self._redis, "publish"):
                    self._redis.publish(
                        self._channel(),
                        json.dumps({
                            "source": source,
                            "reason": reason,
                            "session_id": session_id,
                            "global": is_global,
                        }).encode("utf-8"),
                    )
            except Exception:
                logger.debug("Distributed KillSwitch publish failed", exc_info=True)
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

        # Invoke ONLY callbacks belonging to the killed session (or all callbacks on global kill).
        if is_global or session_id is None:
            callbacks: List[Callable[[], None]] = list(self._cancellation_callbacks)
            for bucket in self._session_cancellables.values():
                for cb in bucket:
                    if cb not in callbacks:
                        callbacks.append(cb)
        else:
            callbacks = list(self._session_cancellables.get(session_id, ()))

        for callback in callbacks:
            try:
                callback()
            except Exception as e:
                logger.error(f"[KillSwitch] Error during cancellation callback: {e}")

        await self.event_bus.publish(ExecutionCancelled(reason=event.reason))

    def _read_remote_flag(self, key: str) -> Optional[str]:
        if self._redis is None:
            return None
        try:
            raw = self._redis.get(key)
            if raw is None:
                return None
            return raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
        except Exception:
            return None

    def is_activated(self, session_id: Optional[str] = None) -> bool:
        if self._redis is not None:
            if self._read_remote_flag(self._global_key()) is not None:
                return True
            if session_id and self._read_remote_flag(self._session_key(session_id)) is not None:
                return True
            # Remote Redis is authoritative when configured (honors cross-pod reset()).
            if session_id:
                self._killed_sessions.discard(session_id)
            return False
        if self._activated:
            return True
        if session_id and session_id in self._killed_sessions:
            return True
        return False

    def kill_reason(self, session_id: Optional[str] = None) -> Optional[str]:
        if session_id and session_id in self._reasons:
            return self._reasons[session_id]
        if session_id:
            remote_sess = self._read_remote_flag(self._session_key(session_id))
            if remote_sess is not None:
                return remote_sess
        if "__global__" in self._reasons:
            return self._reasons["__global__"]
        return self._read_remote_flag(self._global_key())

    def reset(self, session_id: Optional[str] = None) -> None:
        if session_id:
            self._killed_sessions.discard(session_id)
            self._reasons.pop(session_id, None)
            if self._redis is not None:
                try:
                    self._redis.delete(self._session_key(session_id))
                except Exception:
                    pass
        else:
            self._activated = False
            self._killed_sessions.clear()
            self._reasons.clear()
            if self._redis is not None:
                try:
                    self._redis.delete(self._global_key())
                except Exception:
                    pass
