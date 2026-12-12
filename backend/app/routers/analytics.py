from datetime import datetime, timedelta, timezone
import json

from fastapi import APIRouter, Depends

from app.database import get_database
from app.services.access_service import verify_workspace_access as _verify_workspace_access
from app.services.auth_service import get_current_user
from app.services.metrics_service import get_metrics_snapshot
from app.services.redis_service import get_redis_client

router = APIRouter(prefix="/api/analytics", tags=["analytics"])
metrics_router = APIRouter(tags=["metrics"])


@metrics_router.get("/api/metrics")
async def read_metrics(_user: dict = Depends(get_current_user)):
    """Return structured in-process counters for outcomes, approvals, and parked resumes."""
    return get_metrics_snapshot()

async def verify_workspace_access(workspace_id: str, user: dict) -> dict:
    db = get_database()
    res = await _verify_workspace_access(db, workspace_id, user)
    return res["workspace"]

@router.get("/kpis")
async def get_kpis(workspace_id: str, user: dict = Depends(get_current_user)):
    # Try Redis cache first
    redis = await get_redis_client()
    cache_key = f"kpis:{workspace_id}"
    if redis:
        cached = await redis.get(cache_key)
        if cached:
            return json.loads(cached)
    
    db = get_database()
    await verify_workspace_access(workspace_id, user)
    
    # KPIs: active projects, running sessions (we don't track running sessions anymore, so this is total executions), etc.
    active_projects = await db.projects.count_documents({"workspace_id": workspace_id, "is_active": True})
    
    pipeline = [
        {
            "$match": {
                "context.workspace_id": workspace_id
            }
        },
        {
            "$group": {
                "_id": None,
                "total_tokens": {"$sum": "$metrics.cost.total_tokens"},
                "total_cost": {"$sum": "$metrics.cost.estimated_cost_usd"},
                "avg_latency": {"$avg": "$summary.duration_ms"},
                "completed": {"$sum": {"$cond": [{"$eq": ["$status", "SUCCESS"]}, 1, 0]}},
                "errored": {"$sum": {"$cond": [{"$eq": ["$status", "FAILED"]}, 1, 0]}},
                "blocked": {"$sum": {"$cond": [{"$eq": ["$status", "BLOCKED"]}, 1, 0]}},
                "total": {"$sum": 1},
                "total_tools": {"$sum": "$summary.tools_used"}
            }
        }
    ]
    
    cursor = db.execution_reports.aggregate(pipeline)
    agg = await cursor.to_list(length=1)
    
    if agg:
        res = agg[0]
        token_usage = res.get("total_tokens", 0)
        total_cost = res.get("total_cost", 0.0)
        avg_latency = round(res.get("avg_latency") or 0.0)
        completed = res.get("completed", 0)
        total = res.get("total", 0)
        blocked = res.get("blocked", 0)
        total_tools = res.get("total_tools", 0)
        
        success_rate = round((completed / total) * 100, 1) if total > 0 else 0
    else:
        token_usage = 0
        total_cost = 0.0
        avg_latency = 0
        success_rate = 0
        total = 0
        blocked = 0
        total_tools = 0
        
    result = {
        "activeProjects": active_projects,
        "totalExecutions": total,
        "totalToolCalls": total_tools,
        "tokenUsage": token_usage,
        "totalCost": round(total_cost, 2),
        "avgLatency": avg_latency,
        "successRate": success_rate,
        "blockedExecutions": blocked
    }
    
    # Cache for 30 seconds
    if redis:
        await redis.setex(cache_key, 30, json.dumps(result))
    
    return result

@router.get("/charts")
async def get_charts(workspace_id: str, days: int = 14, user: dict = Depends(get_current_user)):
    # Try Redis cache first
    redis = await get_redis_client()
    cache_key = f"charts:{workspace_id}:{days}"
    if redis:
        cached = await redis.get(cache_key)
        if cached:
            return json.loads(cached)
    
    db = get_database()
    await verify_workspace_access(workspace_id, user)
    
    now = datetime.now(timezone.utc)
    date_list = [(now - timedelta(days=i)).strftime("%m-%d") for i in range(days - 1, -1, -1)]
    start_date = now - timedelta(days=days)
    
    pipeline = [
        {
            "$match": {
                "context.workspace_id": workspace_id,
                "audit.created_at": {"$gte": start_date.isoformat()}
            }
        },
        {
            "$project": {
                "day": {"$substr": ["$audit.created_at", 5, 5]},
                "tokens": {"$ifNull": ["$metrics.cost.total_tokens", 0]},
                "cost": {"$ifNull": ["$metrics.cost.estimated_cost_usd", 0.0]},
                "tools": {"$ifNull": ["$summary.tools_used", 0]}
            }
        },
        {
            "$group": {
                "_id": "$day",
                "tokens": {"$sum": "$tokens"},
                "cost": {"$sum": "$cost"},
                "sessions": {"$sum": 1},
                "tools": {"$sum": "$tools"}
            }
        }
    ]
    
    cursor = db.execution_reports.aggregate(pipeline)
    daily_results = {}
    async for doc in cursor:
        daily_results[doc["_id"]] = doc
        
    tokens_series = []
    cost_series = []
    sessions_series = []
    tools_series = []
    
    for d in date_list:
        metrics = daily_results.get(d, {})
        tokens_series.append({"date": d, "value": metrics.get("tokens", 0)})
        cost_series.append({"date": d, "value": metrics.get("cost", 0.0)})
        sessions_series.append({"date": d, "value": metrics.get("sessions", 0)})
        tools_series.append({"date": d, "value": metrics.get("tools", 0)})
        
    result = {
        "tokens": tokens_series,
        "cost": cost_series,
        "sessions": sessions_series,
        "tools": tools_series
    }
    
    # Cache for 30 seconds
    if redis:
        await redis.setex(cache_key, 30, json.dumps(result))
    
    return result

@router.get("/tool-mix")
async def get_tool_mix(workspace_id: str, user: dict = Depends(get_current_user)):
    # Try Redis cache first
    redis = await get_redis_client()
    cache_key = f"tool-mix:{workspace_id}"
    if redis:
        cached = await redis.get(cache_key)
        if cached:
            return json.loads(cached)
    
    db = get_database()
    await verify_workspace_access(workspace_id, user)
    
    pipeline = [
        {
            "$match": {
                "context.workspace_id": workspace_id,
                "tool_calls": {"$exists": True, "$not": {"$size": 0}}
            }
        },
        {
            "$unwind": "$tool_calls"
        },
        {
            "$group": {
                "_id": "$tool_calls.tool",
                "value": {"$sum": 1}
            }
        },
        {
            "$sort": {"value": -1}
        },
        {
            "$limit": 10
        }
    ]
    
    cursor = db.execution_reports.aggregate(pipeline)
    db_mix = []
    async for doc in cursor:
        db_mix.append({"n": doc["_id"], "v": doc["value"]})
    
    # Cache for 30 seconds
    if redis:
        await redis.setex(cache_key, 30, json.dumps(db_mix))
    
    return db_mix
