from datetime import datetime, timezone
from typing import Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.database import get_database
from app.models import LogCreate, LogEntry
from app.services.access_service import (
    WRITER_ROLES,
    list_accessible_workspace_ids,
    verify_project_access,
    verify_workspace_access,
)
from app.services.auth_service import get_current_user

router = APIRouter(prefix="/api/logs", tags=["logs"])


@router.get("", response_model=list[LogEntry])
async def list_logs(
    workspace_id: Optional[str] = None,
    project_id: Optional[str] = None,
    level: Optional[str] = None,
    source: Optional[str] = None,
    sessionId: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=1000),
    user: dict = Depends(get_current_user),
):
    db = get_database()
    if project_id:
        proj_access = await verify_project_access(db, project_id, user)
        ws_ids = [proj_access["project"]["workspace_id"]]
    elif workspace_id:
        await verify_workspace_access(db, workspace_id, user)
        ws_ids = [workspace_id]
    else:
        ws_ids = await list_accessible_workspace_ids(db, user)

    if not ws_ids:
        return []

    query: dict = {"workspace_id": {"$in": ws_ids}}
    if project_id:
        query["project_id"] = project_id
    if level:
        query["level"] = level
    if source:
        query["source"] = source
    if sessionId:
        query["meta.sessionId"] = sessionId

    cursor = db.logs.find(query).sort("ts", -1).limit(limit)
    logs = []
    async for doc in cursor:
        logs.append(LogEntry(**doc))
    return logs


@router.post("", response_model=LogEntry, status_code=status.HTTP_201_CREATED)
async def create_log(
    log_in: LogCreate,
    workspace_id: Optional[str] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    db = get_database()
    target_proj = log_in.project_id
    if target_proj:
        proj_access = await verify_project_access(db, target_proj, user, allowed_roles=WRITER_ROLES)
        target_ws = proj_access["project"]["workspace_id"]
    else:
        candidate_ws = log_in.workspace_id or workspace_id
        if candidate_ws:
            await verify_workspace_access(db, candidate_ws, user, allowed_roles=WRITER_ROLES)
            target_ws = candidate_ws
        else:
            accessible = await list_accessible_workspace_ids(db, user)
            if len(accessible) != 1:
                raise HTTPException(status_code=400, detail="workspace_id is required")
            await verify_workspace_access(db, accessible[0], user, allowed_roles=WRITER_ROLES)
            target_ws = accessible[0]

    log_id = f"log_{uuid.uuid4().hex[:12]}"
    log_doc = {
        "_id": log_id,
        "workspace_id": target_ws,
        "project_id": target_proj,
        "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "level": log_in.level,
        "source": log_in.source,
        "message": log_in.message,
        "meta": log_in.meta,
    }

    await db.logs.insert_one(log_doc)
    return LogEntry(**log_doc)
