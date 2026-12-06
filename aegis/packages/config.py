from typing import Any
from dataclasses import dataclass, field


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
    hitl_timeout_seconds: float = 300.0
    hitl_poll_interval_seconds: float = 1.0
    approval_client: Any = None

    # Session budget enforcement (None = unlimited for that dimension).
    budget_max_tool_calls: int | None = None
    budget_max_total_tokens: int | None = None
    budget_max_executions: int | None = None
    
    

