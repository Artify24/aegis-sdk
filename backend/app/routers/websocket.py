from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query
from typing import Dict, List
import json
import jwt

from app.config import settings
from app.database import get_database

router = APIRouter(prefix="/api/ws", tags=["websocket"])

WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_FORBIDDEN = 4403


class ConnectionManager:
    def __init__(self):
        # Maps project_id -> list of connected WebSocket objects
        self.active_connections: Dict[str, List[WebSocket]] = {}

    async def connect(self, project_id: str, websocket: WebSocket):
        await websocket.accept()
        if project_id not in self.active_connections:
            self.active_connections[project_id] = []
        self.active_connections[project_id].append(websocket)

    def disconnect(self, project_id: str, websocket: WebSocket):
        if project_id in self.active_connections:
            if websocket in self.active_connections[project_id]:
                self.active_connections[project_id].remove(websocket)
            if not self.active_connections[project_id]:
                del self.active_connections[project_id]

    async def broadcast_to_project(self, project_id: str, message: dict):
        if project_id in self.active_connections:
            for connection in list(self.active_connections[project_id]):
                try:
                    await connection.send_json(message)
                except Exception:
                    self.disconnect(project_id, connection)

manager = ConnectionManager()


async def _authenticate_ws(websocket: WebSocket, project_id: str, token: str) -> bool:
    """Validate the dashboard JWT and confirm the user owns the project."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except jwt.PyJWTError:
        return False

    user_id = payload.get("sub")
    if not user_id:
        return False

    db = get_database()
    project = await db.projects.find_one(
        {"_id": project_id, "owner_id": user_id, "is_active": True}
    )
    return project is not None


@router.websocket("/project/{project_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    project_id: str,
    token: str = Query(default=""),
):
    # Browsers cannot set Authorization headers on WebSocket handshakes,
    # so the dashboard JWT is passed as a signed short-lived query param.
    authorized = token and await _authenticate_ws(websocket, project_id, token)
    if not authorized:
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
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
