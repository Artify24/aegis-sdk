import os
from typing import Any
from dataclasses import dataclass, field


def env_flag(name: str, default: bool = False) -> bool:
    """Parse boolean rollout/configuration environment variables consistently."""
    raw = os.getenv(name)
    if raw is None:
        return default
    norm = str(raw).strip().lower()
    if norm in ("1", "true", "yes", "on"):
        return True
    if norm in ("0", "false", "no", "off"):
        return False
    return default


def normalize_aegis_mode(mode: Any = "enforce") -> str:
    """Normalize Aegis enforcement mode strictly ('enforce' or 'monitor')."""
    if mode is None or (isinstance(mode, str) and not mode.strip()):
        return "enforce"
    m = str(mode).strip().lower()
    if m in ("monitor", "monitoring"):
        return "monitor"
    if m == "enforce":
        return "enforce"
    raise ValueError(f"Unsupported Aegis mode {mode!r}. Supported modes: 'enforce', 'monitor'.")


@dataclass(slots=True)
class AegisConfig:
    """Configuration for an Aegis agent."""
    model: str
    temperature: float = 0.5
    memory:bool = False
    tools:list[Any] = field(default_factory=list)
    max_tokens: int | None = 1024
    stream: bool = False
    fallback_model: str | None = None
    timeout_seconds: int = 45
    system_prompt: str | None = None
    provider: Any = None
    mode: str = "enforce"
    hitl_mode: str = "chat"
    hitl_timeout_seconds: float = 3600.0
    hitl_poll_interval_seconds: float = 1.0
    approval_client: Any = None
    approval_public_keys: dict[str, str] | None = None

    # Phase 0-6 rollout / remediation controls
    parking_enabled: bool = field(default_factory=lambda: env_flag("AEGIS_PARKING_ENABLED", True))
    security_override_enabled: bool = field(default_factory=lambda: env_flag("AEGIS_SECURITY_OVERRIDE_ENABLED", True))
    security_override_require_admin: bool = True
    planner_schema_retry_enabled: bool = field(default_factory=lambda: env_flag("AEGIS_PLANNER_SCHEMA_RETRY_ENABLED", True))

    # Session budget & backpressure limits (None / 0 = unlimited for that dimension).
    budget_max_tool_calls: int | None = None
    budget_max_total_tokens: int | None = None
    budget_max_executions: int | None = None
    max_prompt_chars: int = field(default_factory=lambda: int(os.getenv("AEGIS_MAX_PROMPT_CHARS", "32768") or "32768"))
    max_tool_args_bytes: int = field(default_factory=lambda: int(os.getenv("AEGIS_MAX_TOOL_ARGS_BYTES", "65536") or "65536"))
    max_concurrent_runs: int = field(default_factory=lambda: int(os.getenv("AEGIS_MAX_CONCURRENT_RUNS", "0") or "0"))
    max_steps: int = field(default_factory=lambda: int(os.getenv("AEGIS_MAX_STEPS", "25") or "25"))

    # Distributed multi-node state backend ("memory" | "mongo" | "redis" | "postgres")
    environment: str = field(default_factory=lambda: os.getenv("AEGIS_ENV", "development"))
    workspace_id: str = field(default_factory=lambda: os.getenv("AEGIS_WORKSPACE_ID", ""))
    project_id: str = field(default_factory=lambda: os.getenv("AEGIS_PROJECT_ID", ""))
    agent_id: str = field(default_factory=lambda: os.getenv("AEGIS_AGENT_ID", ""))
    state_backend: str = field(default_factory=lambda: os.getenv("AEGIS_STATE_BACKEND", "memory"))
    state_url: str | None = field(default_factory=lambda: os.getenv("AEGIS_STATE_URL") or os.getenv("AEGIS_MONGO_URI") or None)
    state_mongo_db: str = field(default_factory=lambda: os.getenv("AEGIS_MONGO_DB", "aegis_runtime"))
    state_mongo_db_client: Any = None
    state_encryption_key: str | None = None
    state_lease_ttl_seconds: int = 60
    state_session_ttl_seconds: int = 86400 * 7
    state_checkpoint_max_bytes: int = 4 * 1024 * 1024
    state_dual_write: bool = field(default_factory=lambda: env_flag("AEGIS_DUAL_WRITE", False))
    state_shadow_read: bool = field(default_factory=lambda: env_flag("AEGIS_SHADOW_READ", False))
    telemetry_outbox_max_retries: int = 5
    state_redis_client: Any = None


def validate_sdk_config(config: AegisConfig) -> None:
    """Fail fast on unsafe or incomplete SDK configuration in staging/production."""
    env_norm = str(getattr(config, "environment", "development") or "development").strip().lower()
    if env_norm not in ("staging", "prod", "production"):
        return

    errors: list[str] = []
    backend = str(getattr(config, "state_backend", "memory") or "memory").strip().lower()
    if backend in ("memory", "local", "inmemory"):
        errors.append("state_backend cannot be 'memory' in staging/production; configure 'mongo', 'redis', or 'postgres'.")

    has_conn = bool(
        getattr(config, "state_url", None)
        or getattr(config, "state_redis_client", None)
        or getattr(config, "state_mongo_db_client", None)
    )
    if backend not in ("memory", "local", "inmemory") and not has_conn:
        errors.append(f"state_backend={backend!r} requires state_url (or an injected client) in staging/production.")

    if backend in ("redis", "mongo", "mongodb"):
        enc = getattr(config, "state_encryption_key", None) or os.getenv("AEGIS_PARK_LEDGER_KEY", "")
        if not str(enc or "").strip():
            errors.append(f"state_backend={backend!r} requires state_encryption_key / AEGIS_PARK_LEDGER_KEY in staging/production.")

    if env_norm in ("prod", "production"):
        hitl_mode = str(getattr(config, "hitl_mode", "chat") or "chat").strip().lower()
        if hitl_mode == "chat" and not str(os.getenv("AEGIS_HITL_SECRET", "")).strip():
            errors.append("AEGIS_HITL_SECRET must be explicitly set in production when hitl_mode='chat'.")

    if errors:
        raise ValueError("Invalid production SDK configuration: " + " | ".join(errors))
    
    

