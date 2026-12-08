from fastapi import APIRouter, Depends, HTTPException, status
from app.models import Project, ProjectCreate, ProjectUpdate, ProjectCreateResponse
from app.database import get_database
from app.services.access_service import ADMIN_ROLES, WRITER_ROLES, verify_project_access, verify_workspace_access
from app.services.auth_service import get_current_user
from app.services.api_key_service import generate_api_key, hash_api_key
from datetime import datetime, timezone
import uuid

router = APIRouter(prefix="/api/projects", tags=["projects"])

@router.get("", response_model=list[Project])
async def list_projects(workspace_id: str, user: dict = Depends(get_current_user)):
    db = get_database()
    await verify_workspace_access(db, workspace_id, user)

    cursor = db.projects.find({"workspace_id": workspace_id, "is_active": True})
    projects = []
    async for doc in cursor:
        projects.append(Project(**doc))
    return projects

@router.post("", response_model=ProjectCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_project(project_in: ProjectCreate, user: dict = Depends(get_current_user)):
    db = get_database()
    await verify_workspace_access(db, project_in.workspace_id, user, allowed_roles=WRITER_ROLES)
        
    project_id = str(uuid.uuid4())
        
    project_doc = {
        "_id": project_id,
        "workspace_id": project_in.workspace_id,
        "owner_id": user["user_id"],
        "name": project_in.name,
        "description": project_in.description,
        "provider": project_in.provider or "OpenAI",
        "sdk_version": project_in.sdk_version or "1.0.0",
        "environment": project_in.environment or "development",
        "status": "healthy",
        "security_override_enabled": True,
        "is_active": True,
        "created_at": datetime.now(timezone.utc)
    }
    
    # Generate default API key
    raw_key = generate_api_key()
    key_hash = hash_api_key(raw_key)
    key_id = str(uuid.uuid4())
    
    key_doc = {
        "_id": key_id,
        "key_id": key_id,
        "project_id": project_id,
        "workspace_id": project_in.workspace_id,
        "name": "Default API Key",
        "key_prefix": raw_key[:10],
        "key_hash": key_hash,
        "is_active": True,
        "created_at": datetime.now(timezone.utc),
        "expires_at": None,
        "last_used_at": None,
        "created_by": user["user_id"]
    }
    
    await db.projects.insert_one(project_doc)
    await db.api_keys.insert_one(key_doc)
    
    return ProjectCreateResponse(
        project=Project(**project_doc),
        default_api_key=raw_key
    )

@router.get("/{id}", response_model=Project)
async def get_project(id: str, user: dict = Depends(get_current_user)):
    db = get_database()
    access = await verify_project_access(db, id, user)
    return Project(**access["project"])

@router.put("/{id}", response_model=Project)
async def update_project(id: str, project_in: ProjectUpdate, user: dict = Depends(get_current_user)):
    db = get_database()
    await verify_project_access(db, id, user, allowed_roles=ADMIN_ROLES)

    update_data = {k: v for k, v in project_in.model_dump(exclude_unset=True).items()}
    if update_data:
        await db.projects.update_one({"_id": id}, {"$set": update_data})
        if "security_override_enabled" in update_data:
            await db.audit_log.insert_one({
                "event_type": "PROJECT_SECURITY_OVERRIDE_TOGGLED",
                "project_id": id,
                "performed_by": user["user_id"],
                "security_override_enabled": bool(update_data["security_override_enabled"]),
                "timestamp": datetime.now(timezone.utc),
            })
    doc = await db.projects.find_one({"_id": id})

    return Project(**doc)

@router.delete("/{id}")
async def delete_project(id: str, user: dict = Depends(get_current_user)):
    db = get_database()
    await verify_project_access(db, id, user, allowed_roles=ADMIN_ROLES)

    await db.projects.update_one({"_id": id}, {"$set": {"is_active": False}})
    await db.api_keys.update_many({"project_id": id}, {"$set": {"is_active": False}})

    return {"message": "Project successfully deleted."}
