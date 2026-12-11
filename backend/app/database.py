import asyncio
import certifi
from contextlib import suppress
from typing import Optional
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from .config import settings

class Database:
    client: Optional[AsyncIOMotorClient] = None  # type: ignore[type-arg]
    db: Optional[AsyncIOMotorDatabase] = None  # type: ignore[type-arg]
    loop_id: Optional[int] = None

db_helper = Database()

def _current_loop_id() -> Optional[int]:
    try:
        return id(asyncio.get_running_loop())
    except RuntimeError:
        return None

def get_database() -> AsyncIOMotorDatabase:  # type: ignore[type-arg]
    """Return the database instance, reconnecting safely if a serverless event loop changed."""
    running_loop_id = _current_loop_id()
    needs_reconnect = db_helper.db is None or (
        db_helper.client is not None
        and db_helper.loop_id is not None
        and running_loop_id is not None
        and db_helper.loop_id != running_loop_id
    )
    if needs_reconnect:
        connect_to_mongo()
    assert db_helper.db is not None, "Database not connected. Call connect_to_mongo() first."
    return db_helper.db

def connect_to_mongo() -> None:
    if db_helper.client is not None:
        with suppress(Exception):
            db_helper.client.close()
    kwargs: dict = {
        "maxPoolSize": 50,
        "minPoolSize": 5,
        "serverSelectionTimeoutMS": 5000,
        "connectTimeoutMS": 5000,
        "socketTimeoutMS": 15000,
        "retryWrites": True,
        "retryReads": True,
        "w": "majority",
        "readPreference": "primaryPreferred",
    }
    if "mongodb+srv" in settings.MONGODB_URL or "tls=true" in settings.MONGODB_URL.lower():
        kwargs["tlsCAFile"] = certifi.where()
    db_helper.client = AsyncIOMotorClient(settings.MONGODB_URL, **kwargs)
    db_helper.db = db_helper.client[settings.DATABASE_NAME]
    db_helper.loop_id = _current_loop_id()

def close_mongo_connection() -> None:
    if db_helper.client:
        db_helper.client.close()
    db_helper.client = None
    db_helper.db = None
    db_helper.loop_id = None

async def setup_indexes() -> None:
    from contextlib import suppress
    import pymongo
    db = get_database()
    
    # Users
    await db.users.create_index("email", unique=True)
    await db.users.create_index("user_id", unique=True)
    await db.users.create_index("username")
    
    # Workspaces
    await db.workspaces.create_index("workspace_id", unique=True)
    await db.workspaces.create_index("owner_id")
    await db.workspaces.create_index("slug", unique=True)
    
    # Workspace Members
    await db.workspace_members.create_index([("workspace_id", pymongo.ASCENDING), ("user_id", pymongo.ASCENDING)], unique=True)
    await db.workspace_members.create_index("user_id")
    
    # Projects
    await db.projects.create_index("workspace_id")
    await db.projects.create_index("owner_id")
    await db.projects.create_index([("workspace_id", pymongo.ASCENDING), ("name", pymongo.ASCENDING)])
    
    # API Keys
    await db.api_keys.create_index("key_hash", unique=True)
    await db.api_keys.create_index("project_id")
    await db.api_keys.create_index("workspace_id")
    
    # Execution Reports (strictly project-scoped execution_id uniqueness)
    with suppress(Exception):
        existing_indexes = await db.execution_reports.index_information()
        if "context.execution_id_1" in existing_indexes:
            await db.execution_reports.drop_index("context.execution_id_1")
    await db.execution_reports.create_index(
        [("context.project_id", pymongo.ASCENDING), ("context.execution_id", pymongo.ASCENDING)],
        unique=True,
    )
    await db.execution_reports.create_index("context.project_id")
    await db.execution_reports.create_index("context.workspace_id")
    await db.execution_reports.create_index([("context.workspace_id", pymongo.ASCENDING), ("audit.created_at", pymongo.DESCENDING)])
    await db.execution_reports.create_index([("context.project_id", pymongo.ASCENDING), ("status", pymongo.ASCENDING), ("audit.created_at", pymongo.DESCENDING)])
    await db.execution_reports.create_index([("audit.created_at", pymongo.DESCENDING)])
    await db.execution_reports.create_index("status")
    await db.execution_reports.create_index("outcome")
    await db.execution_reports.create_index([("context.project_id", pymongo.ASCENDING), ("audit.created_at", pymongo.DESCENDING)])
    await db.execution_reports.create_index([("context.project_id", pymongo.ASCENDING), ("outcome", pymongo.ASCENDING), ("audit.created_at", pymongo.DESCENDING)])
    
    # Audit Log
    await db.audit_log.create_index([("workspace_id", pymongo.ASCENDING), ("timestamp", pymongo.DESCENDING)])
    await db.audit_log.create_index([("workspace_id", pymongo.ASCENDING), ("event_type", pymongo.ASCENDING), ("timestamp", pymongo.DESCENDING)])
    await db.audit_log.create_index([("approval_id", pymongo.ASCENDING), ("timestamp", pymongo.DESCENDING)])
    await db.audit_log.create_index([("key_id", pymongo.ASCENDING), ("timestamp", pymongo.DESCENDING)])
    await db.audit_log.create_index("event_type")
    # TTL index: 1 year (31536000 seconds)
    await db.audit_log.create_index("timestamp", expireAfterSeconds=31536000)
    
    # Policies & Logs
    await db.policies.create_index("workspace_id")
    await db.policies.create_index([("workspace_id", pymongo.ASCENDING), ("scope", pymongo.ASCENDING)])
    await db.logs.create_index([("workspace_id", pymongo.ASCENDING), ("ts", pymongo.DESCENDING)])

    # Approvals (never add TTL auto-deletion; approval history is retained)
    await db.approvals.create_index("approval_id", unique=True)
    await db.approvals.create_index("approval_kind")
    await db.approvals.create_index([("workspace_id", pymongo.ASCENDING), ("status", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)])
    await db.approvals.create_index([("workspace_id", pymongo.ASCENDING), ("approval_kind", pymongo.ASCENDING), ("status", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)])
    await db.approvals.create_index([("workspace_id", pymongo.ASCENDING), ("status", pymongo.ASCENDING), ("expires_at", pymongo.ASCENDING)])
    await db.approvals.create_index([("project_id", pymongo.ASCENDING), ("status", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)])
    await db.approvals.create_index([("project_id", pymongo.ASCENDING), ("status", pymongo.ASCENDING), ("expires_at", pymongo.ASCENDING)])
    await db.approvals.create_index([("execution_id", pymongo.ASCENDING), ("status", pymongo.ASCENDING)])
    await db.approvals.create_index([("status", pymongo.ASCENDING), ("expires_at", pymongo.ASCENDING)])
    await db.approvals.create_index([("idempotency_key", pymongo.ASCENDING), ("project_id", pymongo.ASCENDING)], unique=True)

    # Email verification & password reset tokens (auto-expire after expires_at)
    await db.email_tokens.create_index("token_hash", unique=True)
    await db.email_tokens.create_index("user_id")
    await db.email_tokens.create_index("expires_at", expireAfterSeconds=0)

    # Enterprise SSO configurations (domain-scoped)
    await db.sso_configs.create_index("workspace_id")
    await db.sso_configs.create_index("domain", unique=True)

    # Phase 2: Execution ingest idempotency, generic idempotency records, effect ledger, and leader locks
    await db.execution_reports.create_index(
        [("context.project_id", pymongo.ASCENDING), ("idempotency_key", pymongo.ASCENDING)],
        unique=True,
        partialFilterExpression={"idempotency_key": {"$type": "string"}},
    )
    await db.idempotency_records.create_index(
        [("scope_id", pymongo.ASCENDING), ("resource", pymongo.ASCENDING), ("idempotency_key", pymongo.ASCENDING)],
        unique=True,
    )
    await db.idempotency_records.create_index("expires_at", expireAfterSeconds=0)
    await db.effect_ledger.create_index(
        [("batch_id", pymongo.ASCENDING), ("tool_call_id", pymongo.ASCENDING)],
        unique=True,
    )
    await db.leader_locks.create_index("lock_name", unique=True)
    await db.leader_locks.create_index("expires_at", expireAfterSeconds=0)
