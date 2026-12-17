"""Policy Cache — Live policy synchronization with background polling.

Provides thread-safe caching of remote policies with ETag/304 support,
monotonic versioning, and immutable snapshots for safe concurrent access.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import threading
from typing import Any, Optional

from .file_policy import FilePolicySet

logger = logging.getLogger("aegis.policy.cache")


@dataclass(frozen=True)
class PolicySnapshot:
    """Immutable snapshot of policy state at a point in time."""
    
    policy_hash: str
    policy_set: Optional[FilePolicySet]
    nl_policies: list[str]
    version: int


class PolicyCache:
    """Thread-safe policy cache with background synchronization.
    
    Maintains an immutable PolicySnapshot that can be safely read by multiple
    threads/concurrent tasks. Background polling updates the snapshot atomically
    when remote policies change (detected via ETag/policy_hash).
    """
    
    def __init__(
        self,
        *,
        base_policy_set: Optional[FilePolicySet] = None,
        base_policies: Optional[list[Any]] = None,
        approval_client: Any = None,
        poll_interval_seconds: float = 20.0,
    ) -> None:
        """Initialize the policy cache.
        
        Args:
            base_policy_set: Local FilePolicySet to merge remote rules into (for AegisBootstrap/wrappers).
            base_policies: List of base policy objects (for Aegis/PolicyHook raw NL rules).
            approval_client: Client with fetch_bootstrap() method for remote polling.
            poll_interval_seconds: Interval between background sync attempts.
        """
        self._lock = threading.RLock()
        self._base_policy_set = base_policy_set
        self._approval_client = approval_client
        self._poll_interval = poll_interval_seconds
        self._stop_event = threading.Event()
        self._background_thread: Optional[threading.Thread] = None
        self._background_task: Optional[Any] = None  # asyncio.Task for async variant
        
        # Initial snapshot
        self._snapshot = PolicySnapshot(
            policy_hash="",
            policy_set=base_policy_set,
            nl_policies=[],
            version=1,
        )
        
        # Apply initial base policies if provided
        if base_policies:
            self._apply_base_policies(base_policies)
    
    def _apply_base_policies(self, base_policies: list[Any]) -> None:
        """Apply initial base policies to build starting snapshot."""
        policies = base_policies or []
        # Compute hash from base policies
        sorted_policies = sorted(
            [p for p in policies if isinstance(p, dict)],
            key=lambda p: p.get("id", ""),
        )
        canonical = json.dumps(sorted_policies, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        policy_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        
        nl_rules = [
            f"{p.get('name', '')}: {p.get('description', '')}".strip(": ")
            for p in policies
            if isinstance(p, dict) and (p.get("name") or p.get("description"))
        ]
        
        with self._lock:
            self._snapshot = PolicySnapshot(
                policy_hash=policy_hash,
                policy_set=self._snapshot.policy_set,
                nl_policies=nl_rules,
                version=self._snapshot.version + 1,
            )
    
    def current(self) -> PolicySnapshot:
        """Return the current immutable policy snapshot.
        
        Thread-safe: acquires lock briefly to return the frozen snapshot.
        """
        with self._lock:
            return self._snapshot
    
    def apply_bootstrap_data(self, data: dict[str, Any]) -> bool:
        """Apply bootstrap data from remote, returning True if snapshot changed.
        
        Args:
            data: Bootstrap response dict with 'policies' and 'policy_hash' keys.
            
        Returns:
            True if policy_hash changed and snapshot was updated, False otherwise.
        """
        policies = data.get("policies") or []
        new_hash = str(data.get("policy_hash") or "")
        
        # If hash not provided, compute it (same logic as backend _compute_policy_hash)
        if not new_hash:
            sorted_policies = sorted(
                [p for p in policies if isinstance(p, dict)],
                key=lambda p: p.get("id", ""),
            )
            canonical = json.dumps(sorted_policies, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            new_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        
        with self._lock:
            # No change - keep current snapshot
            if new_hash == self._snapshot.policy_hash:
                return False
            
            # Build NL rules list from policies
            nl_rules = [
                f"{p.get('name', '')}: {p.get('description', '')}".strip(": ")
                for p in policies
                if isinstance(p, dict) and (p.get("name") or p.get("description"))
            ]
            
            # Build new FilePolicySet from immutable base_policy_set so deleted/disabled rules are removed
            new_policy_set = None
            if self._base_policy_set is not None:
                new_policy_set = self._base_policy_set.with_remote_rules(policies)
            
            # Atomically replace snapshot
            self._snapshot = PolicySnapshot(
                policy_hash=new_hash,
                policy_set=new_policy_set,
                nl_policies=nl_rules,
                version=self._snapshot.version + 1,
            )
            logger.debug("Policy cache updated: version=%d, hash=%s", self._snapshot.version, new_hash[:16])
            return True
    
    async def refresh_once(self) -> bool:
        """Fetch bootstrap once and apply if changed.
        
        Returns True if snapshot was updated, False otherwise (including on 304 or errors).
        """
        if self._approval_client is None:
            logger.debug("No approval client configured, skipping refresh")
            return False
        
        current_hash = self.current().policy_hash
        
        try:
            # Pass If-None-Match header for 304 support
            data = await self._approval_client.fetch_bootstrap(if_none_match=current_hash)
        except Exception as exc:
            logger.debug("Policy refresh failed: %s", exc)
            return False
        
        # 304 Not Modified - client returns None
        if data is None:
            logger.debug("Policy refresh: 304 Not Modified")
            return False
        
        # Apply new data
        return self.apply_bootstrap_data(data)
    
    def start_background_sync(self) -> None:
        """Start background polling thread (sync callers, e.g., AegisBootstrap)."""
        if self._background_thread is not None and self._background_thread.is_alive():
            return  # Already running
        
        self._stop_event.clear()
        self._background_thread = threading.Thread(
            target=self._background_sync_loop,
            name="aegis-policy-sync",
            daemon=True,
        )
        self._background_thread.start()
        logger.info("Started policy background sync (interval=%.1fs)", self._poll_interval)
    
    def stop_background_sync(self) -> None:
        """Stop background polling thread."""
        self._stop_event.set()
        if self._background_thread is not None:
            self._background_thread.join(timeout=5.0)
            self._background_thread = None
        logger.info("Stopped policy background sync")
    
    def _background_sync_loop(self) -> None:
        """Background thread target: poll until stop_event is set."""
        while not self._stop_event.wait(self._poll_interval):
            try:
                if self._approval_client is not None and hasattr(self._approval_client, "fetch_bootstrap_sync"):
                    current_hash = self.current().policy_hash
                    data = self._approval_client.fetch_bootstrap_sync(if_none_match=current_hash)
                    if data is not None:
                        self.apply_bootstrap_data(data)
                else:
                    import asyncio
                    asyncio.run(self.refresh_once())
            except Exception as exc:
                logger.debug("Background policy sync error: %s", exc)
    
    async def start_background_sync_async(self) -> None:
        """Start background polling task (async callers, e.g., Aegis)."""
        if self._background_task is not None and not self._background_task.done():
            return  # Already running
        
        self._stop_event.clear()
        import asyncio
        self._background_task = asyncio.create_task(self._background_sync_loop_async())
        logger.info("Started policy background sync async (interval=%.1fs)", self._poll_interval)
    
    async def stop_background_sync_async(self) -> None:
        """Stop background polling task."""
        self._stop_event.set()
        if self._background_task is not None:
            try:
                await asyncio.wait_for(self._background_task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._background_task.cancel()
                try:
                    await self._background_task
                except asyncio.CancelledError:
                    pass
            self._background_task = None
        logger.info("Stopped policy background sync async")
    
    async def _background_sync_loop_async(self) -> None:
        """Background async task target: poll until stop_event is set."""
        import asyncio
        while not self._stop_event.is_set():
            try:
                await asyncio.sleep(self._poll_interval)
                if self._stop_event.is_set():
                    break
                await self.refresh_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Background policy sync error: %s", exc)
    
    def shutdown(self) -> None:
        """Shutdown both sync and async background tasks."""
        self.stop_background_sync()
        # Note: async shutdown requires await, caller should call stop_background_sync_async()