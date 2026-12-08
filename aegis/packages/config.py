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
    hitl_timeout_seconds: float = 900.0
    hitl_poll_interval_seconds: float = 1.0
    approval_client: Any = None
    approval_public_keys: dict[str, str] | None = None

    # Phase 0-6 rollout / remediation controls
    parking_enabled: bool = field(default_factory=lambda: env_flag("AEGIS_PARKING_ENABLED", True))
    security_override_enabled: bool = field(default_factory=lambda: env_flag("AEGIS_SECURITY_OVERRIDE_ENABLED", True))
    security_override_require_admin: bool = True
    planner_schema_retry_enabled: bool = field(default_factory=lambda: env_flag("AEGIS_PLANNER_SCHEMA_RETRY_ENABLED", True))

    # Session budget enforcement (None = unlimited for that dimension).
    budget_max_tool_calls: int | None = None
    budget_max_total_tokens: int | None = None
    budget_max_executions: int | None = None

    # Distributed multi-node state backend ("memory" | "redis" | "postgres")
    state_backend: str = field(default_factory=lambda: os.getenv("AEGIS_STATE_BACKEND", "memory"))
    state_url: str | None = field(default_factory=lambda: os.getenv("AEGIS_STATE_URL") or None)
    state_encryption_key: str | None = None
    state_lease_ttl_seconds: int = 60
    state_session_ttl_seconds: int = 86400 * 7
    state_redis_client: Any = None
    
    

