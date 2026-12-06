"""WebSocket endpoints for real-time project execution and workspace approval events."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.config import settings
from app.database import get_database
from app.services.access_service import (
    get_workspace_role,
    resolve_user_from_token,
    verify_project_access,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ws", tags=["websocket"])

WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_FORBIDDEN = 4403


class ConnectionManager:
    """In-memory connection manager scoped by `project_id`."""

    def __init__(self) -> None:
        self.active_connections: Dict[str, List[WebSocket]] = {}

    async def connect(self, project_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.setdefault(project_id, []).append(websocket)

    def disconnect(self, project_id: str, websocket: WebSocket) -> None:
        conns = self.active_connections.get(project_id)
        if not conns:
            return
        if websocket in conns:
            conns.remove(websocket)
        if not conns:
            self.active_connections.pop(project_id, None)

    async def broadcast_to_project(self, project_id: str, message: dict) -> None:
        for connection in list(self.active_connections.get(project_id, [])):
            try:
                await connection.send_json(message)
            except Exception:
                self.disconnect(project_id, connection)


class WorkspaceConnectionManager:
    """
    Connection manager scoped by `workspace_id` with optional Redis pub/sub fan-out.
    Falls back transparently to in-memory broadcast when `REDIS_URL` is unset.
    """

    def __init__(self) -> None:
        self.active_connections: Dict[str, List[WebSocket]] = {}
        self._redis_tasks: Dict[str, asyncio.Task[Any]] = {}

    def _channel(self, workspace_id: str) -> str:
        return f"aegis:ws:workspace:{workspace_id}"

    async def _get_redis_client(self) -> Optional[Any]:
        if not settings.REDIS_URL:
            return None
        try:
            import redis.asyncio as aioredis  # type: ignore[import-not-found]

            return aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        except Exception as exc:
            logger.debug("Redis pub/sub unavailable, using in-memory WS fan-out: %s", exc)
            return None

    async def _ensure_redis_subscriber(self, workspace_id: str) -> None:
        if workspace_id in self._redis_tasks or not settings.REDIS_URL:
            return
        client = await self._get_redis_client()
        if client is None:
            return

        async def _listen() -> None:
            pubsub = client.pubsub()
            await pubsub.subscribe(self._channel(workspace_id))
            try:
                async for item in pubsub.listen():
                    if item.get("type") != "message":
                        continue
                    try:
                        payload = json.loads(item["data"])
                    except Exception:
                        continue
                    await self._send_local(workspace_id, payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Workspace Redis listener stopped for %s: %s", workspace_id, exc)
            finally:
                with suppress(Exception):
                    await pubsub.unsubscribe(self._channel(workspace_id))
                    await pubsub.close()
                    await client.aclose()

        self._redis_tasks[workspace_id] = asyncio.create_task(_listen())

    async def connect(self, workspace_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.setdefault(workspace_id, []).append(websocket)
        await self._ensure_redis_subscriber(workspace_id)

    def disconnect(self, workspace_id: str, websocket: WebSocket) -> None:
        conns = self.active_connections.get(workspace_id)
        if not conns:
            return
        if websocket in conns:
            conns.remove(websocket)
        if not conns:
            self.active_connections.pop(workspace_id, None)
            task = self._redis_tasks.pop(workspace_id, None)
            if task is not None and not task.done():
                task.cancel()

    async def _send_local(self, workspace_id: str, message: dict) -> None:
        for connection in list(self.active_connections.get(workspace_id, [])):
            try:
                await connection.send_json(message)
            except Exception:
                self.disconnect(workspace_id, connection)

    async def broadcast_to_workspace(self, workspace_id: str, message: dict) -> None:
        if settings.REDIS_URL:
            client = await self._get_redis_client()
            if client is not None:
                try:
                    await client.publish(self._channel(workspace_id), json.dumps(message, default=str))
                    return
                except Exception as exc:
                    logger.debug("Redis publish failed, falling back locally: %s", exc)
                finally:
                    with suppress(Exception):
                        await client.aclose()
        await self._send_local(workspace_id, message)


manager = ConnectionManager()
workspace_manager = WorkspaceConnectionManager()


async def emit_workspace_event(workspace_id: str, message: dict) -> None:
    """Best-effort broadcast helper that never fails callers if WS delivery fails."""
    try:
        await workspace_manager.broadcast_to_workspace(workspace_id, message)
    except Exception as exc:
        logger.debug("Workspace broadcast skipped (%s): %s", workspace_id, exc)


async def _authorize_project_ws(project_id: str, token: str) -> int:
    """Return 0 if authorized, or WebSocket close code (4401/4403)."""
    if not token:
        return WS_CLOSE_UNAUTHORIZED
    db = get_database()
    user = await resolve_user_from_token(db, token)
    if user is None:
        return WS_CLOSE_UNAUTHORIZED
    try:
        await verify_project_access(db, project_id, user, require_approver=False)
        return 0
    except Exception:
        return WS_CLOSE_FORBIDDEN


async def _authorize_workspace_ws(workspace_id: str, token: str) -> int:
    """Return 0 if authorized, or WebSocket close code (4401/4403)."""
    if not token:
        return WS_CLOSE_UNAUTHORIZED
    db = get_database()
    user = await resolve_user_from_token(db, token)
    if user is None:
        return WS_CLOSE_UNAUTHORIZED
    role = await get_workspace_role(db, workspace_id, user)
    if role is None:
        return WS_CLOSE_FORBIDDEN
    return 0


@router.websocket("/project/{project_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    project_id: str,
    token: str = Query(default=""),
):
    close_code = await _authorize_project_ws(project_id, token)
    if close_code:
        await websocket.close(code=close_code)
        return

    await manager.connect(project_id, websocket)
    try:
        while True:
            data = await websocket.receive_text()
            payload = json.loads(data) if data else {}
            if payload.get("action") == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        manager.disconnect(project_id, websocket)
    except Exception:
        manager.disconnect(project_id, websocket)


@router.websocket("/workspace/{workspace_id}")
async def workspace_websocket_endpoint(
    websocket: WebSocket,
    workspace_id: str,
    token: str = Query(default=""),
):
    close_code = await _authorize_workspace_ws(workspace_id, token)
    if close_code:
        await websocket.close(code=close_code)
        return

    await workspace_manager.connect(workspace_id, websocket)
    try:
        while True:
            data = await websocket.receive_text()
            payload = json.loads(data) if data else {}
            if payload.get("action") == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        workspace_manager.disconnect(workspace_id, websocket)
    except Exception:
        workspace_manager.disconnect(workspace_id, websocket)
