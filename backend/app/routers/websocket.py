"""WebSocket endpoints for real-time project execution and workspace approval events."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
import os
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.config import settings
from app.database import get_database
from app.services.access_service import (
    get_workspace_role,
    resolve_user_from_token,
    verify_project_access,
)
from app.services.auth_service import ACCESS_COOKIE_NAME
from app.services.redis_service import consume_ws_ticket, effective_redis_url, get_redis_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ws", tags=["websocket"])

WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_FORBIDDEN = 4403


def _allow_ws_query_token() -> bool:
    if settings.ALLOW_WS_QUERY_TOKEN is not None:
        return bool(settings.ALLOW_WS_QUERY_TOKEN)
    env_name = str(
        os.environ.get("ENVIRONMENT")
        or os.environ.get("AEGIS_ENV")
        or getattr(settings, "ENVIRONMENT", "development")
    ).strip().lower()
    return env_name not in ("production", "prod")


class _BaseRedisPubSubManager:
    """Room-scoped WebSocket connection manager backed by the shared Redis pool."""

    def __init__(self, channel_prefix: str) -> None:
        self._channel_prefix = channel_prefix
        self.active_connections: Dict[str, List[WebSocket]] = {}
        self._redis_tasks: Dict[str, asyncio.Task[Any]] = {}

    def _channel(self, room_id: str) -> str:
        return f"aegis:ws:{self._channel_prefix}:{room_id}"

    async def _ensure_redis_subscriber(self, room_id: str) -> None:
        if room_id in self._redis_tasks or not effective_redis_url():
            return
        client = await get_redis_client()
        if client is None:
            return

        async def _listen() -> None:
            backoff = 1.0
            while room_id in self.active_connections:
                c = await get_redis_client()
                if c is None:
                    await asyncio.sleep(backoff)
                    backoff = min(30.0, backoff * 2.0)
                    continue
                pubsub = c.pubsub()
                try:
                    await pubsub.subscribe(self._channel(room_id))
                    backoff = 1.0
                    async for item in pubsub.listen():
                        if item.get("type") != "message":
                            continue
                        try:
                            payload = json.loads(item["data"])
                        except Exception:
                            continue
                        await self._send_local(room_id, payload)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("WS Redis listener stopped for %s:%s: %s", self._channel_prefix, room_id, exc)
                    await asyncio.sleep(backoff)
                    backoff = min(30.0, backoff * 2.0)
                finally:
                    with suppress(Exception):
                        await pubsub.unsubscribe(self._channel(room_id))
                        await pubsub.close()

        self._redis_tasks[room_id] = asyncio.create_task(_listen())

    async def connect(self, room_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.setdefault(room_id, []).append(websocket)
        await self._ensure_redis_subscriber(room_id)

    def disconnect(self, room_id: str, websocket: WebSocket) -> None:
        conns = self.active_connections.get(room_id)
        if not conns:
            return
        if websocket in conns:
            conns.remove(websocket)
        if not conns:
            self.active_connections.pop(room_id, None)
            task = self._redis_tasks.pop(room_id, None)
            if task is not None and not task.done():
                task.cancel()

    async def _send_local(self, room_id: str, message: dict) -> None:
        for connection in list(self.active_connections.get(room_id, [])):
            try:
                await connection.send_json(message)
            except Exception:
                self.disconnect(room_id, connection)

    async def broadcast(self, room_id: str, message: dict) -> None:
        if effective_redis_url():
            client = await get_redis_client()
            if client is not None:
                try:
                    await client.publish(self._channel(room_id), json.dumps(message, default=str))
                    return
                except Exception as exc:
                    logger.debug("Redis publish failed, falling back locally: %s", exc)
        await self._send_local(room_id, message)


class ConnectionManager(_BaseRedisPubSubManager):
    """Project-scoped WebSocket connection manager with Redis Pub/Sub fan-out."""

    def __init__(self) -> None:
        super().__init__("project")

    async def broadcast_to_project(self, project_id: str, message: dict) -> None:
        await self.broadcast(project_id, message)


class WorkspaceConnectionManager(_BaseRedisPubSubManager):
    """Workspace-scoped WebSocket connection manager with Redis Pub/Sub fan-out."""

    def __init__(self) -> None:
        super().__init__("workspace")

    async def broadcast_to_workspace(self, workspace_id: str, message: dict) -> None:
        await self.broadcast(workspace_id, message)


manager = ConnectionManager()
workspace_manager = WorkspaceConnectionManager()


async def emit_workspace_event(workspace_id: str, message: dict) -> None:
    """Best-effort broadcast helper that never fails callers if WS delivery fails."""
    try:
        await workspace_manager.broadcast_to_workspace(workspace_id, message)
    except Exception as exc:
        logger.debug("Workspace broadcast skipped (%s): %s", workspace_id, exc)


async def _resolve_ws_user(
    db: Any,
    *,
    websocket: WebSocket,
    scope: str,
    resource_id: str,
    ticket: str,
    token: str,
) -> tuple[Optional[dict], int]:
    """Authenticate WS via single-use opaque ticket, HttpOnly cookie, or (dev-only) query token."""
    if ticket:
        ticket_data = await consume_ws_ticket(ticket)
        if not ticket_data:
            return None, WS_CLOSE_UNAUTHORIZED
        if ticket_data.get("scope") != scope or ticket_data.get("resource_id") != resource_id:
            return None, WS_CLOSE_FORBIDDEN
        user_id = ticket_data.get("user_id")
        user = await db.users.find_one({"user_id": user_id}) if user_id else None
        if not user or not user.get("is_active", True):
            return None, WS_CLOSE_UNAUTHORIZED
        return user, 0

    cookie_token = websocket.cookies.get(ACCESS_COOKIE_NAME)
    if cookie_token:
        user = await resolve_user_from_token(db, cookie_token)
        if user is not None:
            return user, 0

    if token and _allow_ws_query_token():
        user = await resolve_user_from_token(db, token)
        if user is not None:
            return user, 0

    return None, WS_CLOSE_UNAUTHORIZED


async def _authorize_project_ws(
    websocket: WebSocket,
    project_id: str,
    *,
    ticket: str,
    token: str,
) -> int:
    """Return 0 if authorized, or WebSocket close code (4401/4403)."""
    db = get_database()
    user, err = await _resolve_ws_user(
        db, websocket=websocket, scope="project", resource_id=project_id, ticket=ticket, token=token
    )
    if err or user is None:
        return err or WS_CLOSE_UNAUTHORIZED
    try:
        await verify_project_access(db, project_id, user, require_approver=False)
        return 0
    except Exception:
        return WS_CLOSE_FORBIDDEN


async def _authorize_workspace_ws(
    websocket: WebSocket,
    workspace_id: str,
    *,
    ticket: str,
    token: str,
) -> int:
    """Return 0 if authorized, or WebSocket close code (4401/4403)."""
    db = get_database()
    user, err = await _resolve_ws_user(
        db, websocket=websocket, scope="workspace", resource_id=workspace_id, ticket=ticket, token=token
    )
    if err or user is None:
        return err or WS_CLOSE_UNAUTHORIZED
    role = await get_workspace_role(db, workspace_id, user)
    if role is None:
        return WS_CLOSE_FORBIDDEN
    return 0


@router.websocket("/project/{project_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    project_id: str,
    ticket: str = Query(default=""),
    token: str = Query(default=""),
):
    close_code = await _authorize_project_ws(websocket, project_id, ticket=ticket, token=token)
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
    ticket: str = Query(default=""),
    token: str = Query(default=""),
):
    close_code = await _authorize_workspace_ws(websocket, workspace_id, ticket=ticket, token=token)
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
