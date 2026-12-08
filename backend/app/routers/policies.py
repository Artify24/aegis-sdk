import secrets
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.database import get_database
from app.models import Policy, PolicyCreate, PolicyUpdate
from app.services.access_service import (
    ADMIN_ROLES,
    WRITER_ROLES,
    list_accessible_workspace_ids,
    verify_workspace_access,
)
from app.services.auth_service import get_current_user

router = APIRouter(prefix="/api/policies", tags=["policies"])


def generate_policy_id() -> str:
    return f"pol_{secrets.token_hex(5)}"


async def _resolve_target_workspace(db, user: dict, workspace_id: Optional[str]) -> str:
    if workspace_id:
        await verify_workspace_access(db, workspace_id, user, allowed_roles=WRITER_ROLES)
        return workspace_id
    accessible = await list_accessible_workspace_ids(db, user)
    if len(accessible) == 1:
        await verify_workspace_access(db, accessible[0], user, allowed_roles=WRITER_ROLES)
        return accessible[0]
    raise HTTPException(status_code=400, detail="workspace_id is required")


@router.get("", response_model=list[Policy])
async def list_policies(
    workspace_id: Optional[str] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    db = get_database()
    if workspace_id:
        await verify_workspace_access(db, workspace_id, user)
        workspace_ids = [workspace_id]
    else:
        workspace_ids = await list_accessible_workspace_ids(db, user)

    if not workspace_ids:
        return []

    cursor = db.policies.find({"workspace_id": {"$in": workspace_ids}})
    policies = []
    async for doc in cursor:
        policies.append(Policy(**doc))
    return policies


@router.post("", response_model=Policy, status_code=status.HTTP_201_CREATED)
async def create_policy(
    policy_in: PolicyCreate,
    workspace_id: Optional[str] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    db = get_database()
    target_ws = await _resolve_target_workspace(db, user, policy_in.workspace_id or workspace_id)

    policy_id = generate_policy_id()
    while await db.policies.find_one({"_id": policy_id}):
        policy_id = generate_policy_id()

    policy_doc = {
        "_id": policy_id,
        "workspace_id": target_ws,
        "name": policy_in.name,
        "enabled": policy_in.enabled if policy_in.enabled is not None else True,
        "scope": policy_in.scope,
        "description": policy_in.description,
        "triggers": 0,
        "created_by": user["user_id"],
    }

    await db.policies.insert_one(policy_doc)
    return Policy(**policy_doc)


@router.put("/{id}", response_model=Policy)
async def update_policy(id: str, policy_in: PolicyUpdate, user: dict = Depends(get_current_user)):
    db = get_database()
    doc = await db.policies.find_one({"_id": id})
    if not doc:
        raise HTTPException(status_code=404, detail="Policy not found")
    ws_id = doc.get("workspace_id")
    if not ws_id:
        raise HTTPException(status_code=403, detail="Not authorized to access this policy")
    await verify_workspace_access(db, ws_id, user, allowed_roles=WRITER_ROLES)

    update_data = {k: v for k, v in policy_in.model_dump(exclude_unset=True).items()}
    if update_data:
        await db.policies.update_one({"_id": id, "workspace_id": ws_id}, {"$set": update_data})
        doc = await db.policies.find_one({"_id": id})

    return Policy(**doc)


@router.delete("/{id}")
async def delete_policy(id: str, user: dict = Depends(get_current_user)):
    db = get_database()
    doc = await db.policies.find_one({"_id": id})
    if not doc:
        raise HTTPException(status_code=404, detail="Policy not found")
    ws_id = doc.get("workspace_id")
    if not ws_id:
        raise HTTPException(status_code=403, detail="Not authorized to delete this policy")
    await verify_workspace_access(db, ws_id, user, allowed_roles=ADMIN_ROLES)

    await db.policies.delete_one({"_id": id, "workspace_id": ws_id})
    return {"message": "Policy successfully deleted."}
