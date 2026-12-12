"""Standalone approval expiry sweeper for Render Background Worker.

This runs as a separate Render Background Worker service (defined in render.yaml).
It uses leader election via Redis so only one instance expires approvals at a time,
even if you scale the worker to multiple replicas.

Deployed via: render.yaml → service type: worker → startCommand: python -m app.services.approval_sweeper
"""

import asyncio
import os
import sys
import uuid

# Ensure backend root is on sys.path for imports
BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from app.database import connect_to_mongo, get_database
from app.services.redis_service import init_redis_pool, acquire_leader_lease, release_leader_lease
from app.services.approval_service import expire_stale_approvals
from app.config import settings


async def main() -> None:
    """Main sweeper loop - runs forever, expires stale approvals on interval."""
    print(f"[Sweeper] Starting Aegis approval expiry sweeper")
    print(f"[Sweeper] Backend root: {BACKEND_ROOT}")
    print(f"[Sweeper] Environment: {os.getenv('ENVIRONMENT', 'development')}")

    # Initialize connections
    await init_redis_pool()
    connect_to_mongo()

    # Configuration
    interval = float(getattr(settings, "APPROVAL_SWEEPER_INTERVAL_SECONDS", 10.0))
    owner_id = f"sweeper-{uuid.uuid4().hex[:10]}"
    lock_name = "aegis:sweeper:approval_expiry"
    lease_ttl = max(15, int(interval * 3))

    print(f"[Sweeper] Configuration:")
    print(f"  Interval: {interval}s")
    print(f"  Owner ID: {owner_id}")
    print(f"  Lock name: {lock_name}")
    print(f"  Lease TTL: {lease_ttl}s")

    consecutive_errors = 0
    max_consecutive_errors = 10

    while True:
        try:
            await asyncio.sleep(interval)

            db = get_database()
            is_leader = await acquire_leader_lease(lock_name, owner_id, ttl_seconds=lease_ttl, db=db)

            if not is_leader:
                # Another instance holds the lease; skip this cycle
                continue

            # We are the leader - expire stale approvals
            expired_count = await expire_stale_approvals(db)

            if expired_count > 0:
                print(f"[Sweeper] Expired {expired_count} stale approval(s)")

            consecutive_errors = 0  # Reset on success

        except asyncio.CancelledError:
            print("[Sweeper] Cancelled, shutting down...")
            # Release lease on clean shutdown
            try:
                await release_leader_lease(lock_name, owner_id, db=get_database())
            except Exception:
                pass
            raise

        except Exception as e:
            consecutive_errors += 1
            print(f"[Sweeper] Error (attempt {consecutive_errors}/{max_consecutive_errors}): {e}")

            if consecutive_errors >= max_consecutive_errors:
                print(f"[Sweeper] Too many consecutive errors, exiting")
                sys.exit(1)

            # Brief backoff before retry
            await asyncio.sleep(min(interval, 5))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("[Sweeper] Interrupted, exiting")
        sys.exit(0)