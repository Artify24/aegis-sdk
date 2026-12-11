import asyncio
from contextlib import asynccontextmanager, suppress
import logging
import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from app.database import connect_to_mongo, close_mongo_connection, get_database, setup_indexes
from app.routers import auth, projects, executions, websocket, policies, logs, risk, analytics, workspaces, api_keys, sdk, approvals, sso
from app.routers.executions import sdk_router as executions_sdk_router
from app.services.approval_service import (
    expire_stale_approvals,
    validate_approval_signing_config,
)
from app.services.redis_service import (
    acquire_leader_lease,
    close_redis_pool,
    effective_redis_url,
    get_redis_client,
    init_redis_pool,
    release_leader_lease,
)
from app.config import settings, strip_outer_quotes, validate_production_config
from app.middleware.csrf import CSRFMiddleware
from app.middleware.request_id import RequestIDMiddleware
from app.middleware.rate_limit import MaxBodySizeMiddleware, limiter
from slowapi.errors import RateLimitExceeded
from slowapi import _rate_limit_exceeded_handler


logger = logging.getLogger(__name__)


async def _approval_expiry_sweeper() -> None:
    import uuid

    interval = max(1.0, float(getattr(settings, "APPROVAL_SWEEPER_INTERVAL_SECONDS", 10.0)))
    owner_id = f"sweeper-{uuid.uuid4().hex[:10]}"
    lock_name = "aegis:sweeper:approval_expiry"
    lease_ttl = max(15, int(interval * 3))
    while True:
        await asyncio.sleep(interval)
        try:
            db = get_database()
            is_leader = await acquire_leader_lease(lock_name, owner_id, ttl_seconds=lease_ttl, db=db)
            if not is_leader:
                continue
            await expire_stale_approvals(db)
        except asyncio.CancelledError:
            with suppress(Exception):
                await release_leader_lease(lock_name, owner_id, db=get_database())
            raise
        except Exception:
            pass


def validate_deployment_environment() -> bool:
    """Validate runtime topology and return True when executing in serverless mode."""
    is_serverless = False
    for var in ("VERCEL", "VERCEL_ENV", "VERCEL_REGION", "AWS_LAMBDA_FUNCTION_NAME", "FUNCTIONS_WORKER_RUNTIME"):
        val = os.environ.get(var)
        if val and str(val).strip().lower() not in ("0", "false", "no"):
            is_serverless = True
            logger.warning(
                "Serverless environment detected (%s=%r): running HTTP API mode; "
                "WebSocket push and background expiry sweeper are disabled (dashboard polls HTTP and approvals expire lazily).",
                var,
                val,
            )
            break

    env_name = (
        strip_outer_quotes(os.environ.get("ENVIRONMENT"))
        or strip_outer_quotes(os.environ.get("AEGIS_ENV"))
        or strip_outer_quotes(getattr(settings, "ENVIRONMENT", "development"))
    ).lower()
    validate_production_config(settings, env_override=env_name)
    is_prod = env_name in ("production", "prod")

    workers = 1
    for w_var in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "APP_WORKERS"):
        raw_w = strip_outer_quotes(os.environ.get(w_var))
        if raw_w:
            try:
                workers = max(workers, int(raw_w))
            except ValueError:
                pass
    workers = max(workers, int(getattr(settings, "WEB_CONCURRENCY", 1) or 1))

    redis_url = effective_redis_url()
    if is_prod and not is_serverless and workers > 1 and not redis_url:
        raise RuntimeError(
            f"Multi-worker production deployment ({workers} workers) requires REDIS_URL "
            "to be configured for WebSocket approval event fan-out."
        )
    return is_serverless


@asynccontextmanager
async def lifespan(app: FastAPI):
    is_serverless = validate_deployment_environment()
    validate_approval_signing_config()
    env_name = str(
        os.environ.get("ENVIRONMENT")
        or os.environ.get("AEGIS_ENV")
        or getattr(settings, "ENVIRONMENT", "development")
    ).strip().lower()
    is_prod = env_name in ("production", "prod")

    await init_redis_pool()

    # Startup: Connect to MongoDB
    sweeper_task = None
    try:
        connect_to_mongo()
        await setup_indexes()
        if not is_serverless:
            sweeper_task = asyncio.create_task(_approval_expiry_sweeper())
    except Exception as e:
        if is_prod:
            raise RuntimeError(f"MongoDB startup/index initialization failed in production: {e}") from e
        print(f"[Aegis Startup Warning] Could not setup mongo indexes: {e}")
    yield
    # Shutdown: Stop background sweeper and close database/Redis clients
    if sweeper_task is not None:
        sweeper_task.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper_task
    await close_redis_pool()
    try:
        close_mongo_connection()
    except Exception:
        pass

app = FastAPI(
    title="Aegis Cloud",
    description="FastAPI + MongoDB enterprise control plane for Aegis SDK.",
    version="2.1.0",
    lifespan=lifespan
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore

# CORS middleware: whitelist trusted origins configured via CORS_ORIGINS
ALLOWED_ORIGINS = list(dict.fromkeys([
    origin for origin in getattr(settings, "CORS_ORIGINS", []) if origin != "*"
] + [
    "http://localhost:3000",
    "http://localhost:8501",
]))

app.add_middleware(MaxBodySizeMiddleware)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(CSRFMiddleware, allowed_origins=ALLOWED_ORIGINS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-Requested-With", "Idempotency-Key", "X-CSRF-Token", "X-Auth-Transport"],
    expose_headers=["X-CSRF-Token"],
)

# Include routers
app.include_router(auth.router)
app.include_router(sso.router)
app.include_router(workspaces.router)
app.include_router(projects.router)
app.include_router(api_keys.router)
app.include_router(sdk.router)
app.include_router(approvals.sdk_router)
app.include_router(approvals.router)
app.include_router(executions_sdk_router)
app.include_router(executions.router)
app.include_router(policies.router)
app.include_router(risk.router)
app.include_router(logs.router)
app.include_router(analytics.router)
app.include_router(analytics.metrics_router)
app.include_router(websocket.router)

@app.get("/")
async def root():
    return {
        "status": "online",
        "service": "Aegis Cloud API",
        "docs": "/docs",
        "redoc": "/redoc"
    }


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/metrics")
async def prometheus_metrics():
    from app.services.metrics_service import export_prometheus_text

    return PlainTextResponse(export_prometheus_text(), media_type="text/plain; version=0.0.4")


@app.get("/readyz")
async def readyz():
    checks: dict[str, str] = {}
    ready = True
    try:
        db = get_database()
        if hasattr(db, "command"):
            await db.command("ping")
        checks["mongodb"] = "ok"
    except Exception as exc:
        checks["mongodb"] = f"error: {type(exc).__name__}"
        ready = False

    if effective_redis_url():
        try:
            client = await get_redis_client()
            if client is None:
                raise RuntimeError("Redis client unavailable")
            await client.ping()
            checks["redis"] = "ok"
        except Exception as exc:
            checks["redis"] = f"error: {type(exc).__name__}"
            ready = False
    else:
        checks["redis"] = "disabled"

    return JSONResponse(
        status_code=200 if ready else 503,
        content={"status": "ready" if ready else "degraded", "checks": checks},
    )

