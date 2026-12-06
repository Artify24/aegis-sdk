import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.database import connect_to_mongo, close_mongo_connection, get_database, setup_indexes
from app.routers import auth, projects, executions, websocket, policies, logs, risk, analytics, workspaces, api_keys, sdk, approvals
from app.routers.executions import sdk_router as executions_sdk_router
from app.services.approval_service import expire_stale_approvals
from app.config import settings
from app.middleware.request_id import RequestIDMiddleware
from app.middleware.rate_limit import limiter
from slowapi.errors import RateLimitExceeded
from slowapi import _rate_limit_exceeded_handler


async def _approval_expiry_sweeper() -> None:
    interval = max(1.0, float(getattr(settings, "APPROVAL_SWEEPER_INTERVAL_SECONDS", 10.0)))
    while True:
        await asyncio.sleep(interval)
        try:
            db = get_database()
            await expire_stale_approvals(db)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Connect to MongoDB
    sweeper_task = None
    try:
        connect_to_mongo()
        await setup_indexes()
        sweeper_task = asyncio.create_task(_approval_expiry_sweeper())
    except Exception as e:
        print(f"[Aegis Startup Warning] Could not setup mongo indexes: {e}")
    yield
    # Shutdown: Stop background sweeper and close database client
    if sweeper_task is not None:
        sweeper_task.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper_task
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

# CORS middleware: whitelist trusted origins for security
ALLOWED_ORIGINS = list(dict.fromkeys([
    origin for origin in getattr(settings, "CORS_ORIGINS", []) if origin != "*"
] + [
    "http://localhost:3000",
    "http://localhost:8501",
    "https://aegis-sdk-six.vercel.app",
]))

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=r"https://.*\-artify24s-projects\.vercel\.app",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-Requested-With", "Idempotency-Key"],
)


# Request ID middleware
app.add_middleware(RequestIDMiddleware)

# Include routers
app.include_router(auth.router)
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
app.include_router(websocket.router)

@app.get("/")
async def root():
    return {
        "status": "online",
        "service": "Aegis Cloud API",
        "docs": "/docs",
        "redoc": "/redoc"
    }

