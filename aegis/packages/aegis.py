"""
Aegis SDK — Public Entry Point
================================

This module defines the :class:`Aegis` class, the single public facade
through which developers interact with the Aegis SDK.

**Design principles:**

- *Composition over inheritance* — every subsystem (runtime, providers,
  memory, tools, events, policies, auth) is a swappable slot behind a
  ``Protocol`` interface.
- *Lightweight construction* — ``__init__`` records configuration; heavy
  work is deferred to :meth:`initialize`.
- *Explicit lifecycle* — ``initialize → start → run → shutdown`` with a
  state machine that prevents illegal transitions.
- *Async-first* — lifecycle methods are coroutines because the runtime,
  providers, and networking layers are inherently asynchronous.
- *Context-manager support* — ``async with Aegis(...) as agent:`` guarantees
  cleanup even on unhandled exceptions.

Typical usage::

    from packages.aegis import Aegis

    async def main() -> None:
        agent = (
            Aegis(name="my-agent")
            .with_provider(my_llm_provider)
            .with_memory(my_memory_backend)
            .with_tools([search, calculator])
        )

        async with agent:
            result = await agent.run("Summarise the quarterly report.")
            print(result)
"""

from __future__ import annotations

import asyncio
import enum
import logging
import os
from typing import (
    Any,
    Optional,
    Protocol,
    runtime_checkable,
)

try:  # typing.Self is 3.11+; typing_extensions backports it for 3.10
    from typing import Self
except ImportError:  # pragma: no cover
    from typing_extensions import Self
from .._version import __version__ as _AEGIS_VERSION
from .brain.errors import BrainError
from .context import ExecutionContext
from .models import AgentRequest
from .policy.base import ApprovalDeniedError
import uuid

__all__ = [
    "Aegis",
    "AegisState",
    "AegisError",
    "AegisStateError",
    "protect",
]

logger = logging.getLogger("aegis")
logger.addHandler(logging.NullHandler())


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class AegisError(Exception):
    """Base exception for all Aegis SDK errors."""


class AegisStateError(AegisError):
    """Raised when a lifecycle method is called in an invalid state."""


# ---------------------------------------------------------------------------
# Lifecycle state machine
# ---------------------------------------------------------------------------


class AegisState(enum.Enum):
    """Represents the current phase of the :class:`Aegis` lifecycle.

    Valid transitions::

        CREATED  ──►  INITIALIZED  ──►  RUNNING  ──►  STOPPED
            │              │               │              │
            └──────────────┴───────────────┴──────► ERRORED
    """

    CREATED = "created"
    INITIALIZED = "initialized"
    RUNNING = "running"
    STOPPED = "stopped"
    ERRORED = "errored"


# Legal transitions: mapping from *current* state to set of *allowed* next states.
_TRANSITIONS: dict[AegisState, set[AegisState]] = {
    AegisState.CREATED: {AegisState.INITIALIZED, AegisState.ERRORED},
    AegisState.INITIALIZED: {AegisState.RUNNING, AegisState.STOPPED, AegisState.ERRORED},
    AegisState.RUNNING: {AegisState.STOPPED, AegisState.ERRORED},
    AegisState.STOPPED: set(),
    AegisState.ERRORED: set(),
}


# ---------------------------------------------------------------------------
# Subsystem protocols (minimal contracts)
# ---------------------------------------------------------------------------
# Each protocol captures *only* what Aegis itself needs to call.  Concrete
# implementations live in their own packages and are never imported here.
# ---------------------------------------------------------------------------


@runtime_checkable
class ConfigProvider(Protocol):
    """Provides configuration values to the SDK."""

    def get(self, key: str, default: Any = None) -> Any: ...
    def require(self, key: str) -> Any: ...


@runtime_checkable
class RuntimeProvider(Protocol):
    """Manages the agent runtime loop (kernel + planner + executor)."""

    async def start(self) -> None: ...
    async def execute(self, prompt: str, **kwargs: Any) -> Any: ...
    async def stop(self) -> None: ...


@runtime_checkable
class LLMProvider(Protocol):
    """Abstraction over a large-language-model backend."""

    @property
    def model_id(self) -> str: ...
    async def generate(self, prompt: str, **kwargs: Any) -> Any: ...


@runtime_checkable
class MemoryProvider(Protocol):
    """Long-term / working memory backend."""

    async def store(self, key: str, value: Any) -> None: ...
    async def recall(self, key: str) -> Any | None: ...
    async def clear(self) -> None: ...


@runtime_checkable
class PolicyProvider(Protocol):
    """Evaluates policies / guardrails on inputs, outputs, and tool invocations."""

    async def evaluate_input(self, state: Any) -> None: ...
    async def evaluate_output(self, response: Any) -> None: ...
    async def evaluate_tool(self, tool_call: dict[str, Any]) -> None: ...


@runtime_checkable
class ToolProvider(Protocol):
    """A single tool that the agent can invoke."""

    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str: ...

    async def execute(self, **kwargs: Any) -> Any: ...


@runtime_checkable
class EventBus(Protocol):
    """Publish / subscribe mechanism for SDK-internal events."""

    def subscribe(self, event_type: str, handler: Any) -> None: ...
    def unsubscribe(self, event_type: str, handler: Any) -> None: ...
    async def publish(self, event_type: str, payload: Any = None) -> None: ...


@runtime_checkable
class AuthProvider(Protocol):
    """Handles authentication and authorisation for external services."""

    async def authenticate(self) -> bool: ...
    async def get_credentials(self) -> dict[str, str]: ...


# ---------------------------------------------------------------------------
# Aegis — Public SDK entry point
# ---------------------------------------------------------------------------


class Aegis:
    """Public facade and lifecycle manager for the Aegis SDK.

    ``Aegis`` is the **only class** that end-users need to import.  It
    composes every subsystem through Protocol-typed slots so that
    implementations remain swappable and independently testable.

    Parameters
    ----------
    name:
        A human-readable identifier for this agent instance.
    version:
        Semantic version string surfaced in logs and telemetry.
    config:
        An optional :class:`ConfigProvider` instance.  When ``None``, a
        default in-memory configuration is created during
        :meth:`initialize`.
    metadata:
        Arbitrary key/value pairs attached to the instance (useful for
        tracing, tagging, or multi-tenant routing).

    Example
    -------
    ::

        agent = (
            Aegis(name="analyst")
            .with_provider(OpenAIProvider(model="gpt-4o"))
            .with_tools([web_search, calculator])
        )

        async with agent:
            answer = await agent.run("What is 42 * 17?")
    """

    # ------------------------------------------------------------------ #
    # Construction
    # ------------------------------------------------------------------ #

    @staticmethod
    def _normalize_mode(mode: str) -> str:
        from .config import normalize_aegis_mode
        return normalize_aegis_mode(mode)

    @staticmethod
    def _normalize_hitl_mode(mode: str | None) -> str:
        raw = (mode if mode is not None else os.getenv("AEGIS_HITL_MODE", "dashboard")) or "dashboard"
        m = str(raw).strip().lower()
        if m == "dashboard":
            return m
        raise ValueError(
            "HITL mode is permanently locked to 'dashboard' and cannot be changed."
        )

    def __init__(
        self,
        name: str = "aegis",
        *,
        version: str = _AEGIS_VERSION,
        mode: str = "enforce",
        hitl_mode: str | None = None,
        hitl_timeout_seconds: float = 3600.0,
        hitl_poll_interval_seconds: float = 1.0,
        verbose: bool = False,
        config: ConfigProvider | None = None,
        metadata: dict[str, Any] | None = None,
        api_key: Optional[str] = None,
        backend_url: Optional[str] = None,
        approval_public_keys: dict[str, str] | None = None,
        provider: LLMProvider | None = None,
        tools: list[Any] | None = None,
        policy: PolicyProvider | str | list[PolicyProvider | str] | None = None,
        memory: MemoryProvider | Any | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.5,
        max_tokens: int | None = 1024,
        timeout_seconds: int = 45,
        fallback_model: Any | None = None,
        **kwargs: Any,
    ) -> None:
        # Identity & Mode
        self._name: str = name
        self._version: str = version
        self._mode: str = self._normalize_mode(mode)  # "monitor" or "enforce"
        self._hitl_mode_explicit: bool = (
            hitl_mode is not None or bool(os.getenv("AEGIS_HITL_MODE", "").strip())
        )
        self._hitl_mode: str = self._normalize_hitl_mode(hitl_mode)
        self._hitl_timeout_seconds: float = float(hitl_timeout_seconds)
        self._hitl_poll_interval_seconds: float = float(hitl_poll_interval_seconds)
        self._verbose: bool = verbose
        self._metadata: dict[str, Any] = metadata or {}
        self._metadata["mode"] = self._mode
        self._api_key: Optional[str] = (
            api_key
            or os.getenv("AEGIS_PROJECT_KEY")
            or os.getenv("AEGIS_API_KEY")
            or os.getenv("AEGIS_BACKEND_KEY")
            or os.getenv("AEGIS_KEY")
        )
        from .observability.store import DEFAULT_BACKEND_URL
        self._backend_url: str = DEFAULT_BACKEND_URL

        self._configure_logging(self._verbose)

        # Lifecycle
        self._state: AegisState = AegisState.CREATED

        # Subsystem slots — all optional until initialize()
        self._config: ConfigProvider | None = config
        self._runtime: RuntimeProvider | None = None
        self._provider: LLMProvider | None = provider
        self._memory: MemoryProvider | None = memory
        self._policies: list[PolicyProvider] = []
        self._tools: list[ToolProvider] = list(tools) if tools else []
        self._event_bus: EventBus | None = None
        self._auth: AuthProvider | None = None
        self._system_prompt: str | None = system_prompt
        self._execution_store: Any | None = None
        self._brain: Any | None = None
        self._approval_client: Any | None = None
        self._owns_approval_client: bool = False
        self._approval_public_keys: dict[str, str] | None = (
            dict(approval_public_keys) if approval_public_keys is not None else None
        )
        self._temperature: float = float(temperature)
        self._max_tokens: int | None = max_tokens
        self._timeout_seconds: int = int(timeout_seconds)
        self._fallback_model: Any | None = fallback_model
        self._last_report: Any | None = None
        # Locked security defaults — cannot be disabled
        self._parking_enabled: bool = True
        self._security_override_explicit: bool = True
        self._security_override_enabled: bool = True
        self._security_override_require_admin: bool = True
        self._parked_ledger: Any | None = None
        self._session_transcript: Any | None = None
        self._session_states: dict[str, dict[str, Any]] = {}
        self._default_correlation_id: str | None = None
        self._global_killed: bool = False
        self._bootstrap_task: asyncio.Task[Any] | None = None

        # Session budget limits (set via .with_budget)
        self._budget_max_tool_calls: int | None = None
        self._budget_max_total_tokens: int | None = None
        self._budget_max_executions: int | None = None
        self._budget_window_seconds: float = 0.0

        # Distributed multi-node state backend settings
        self._state_backend: str = os.getenv("AEGIS_STATE_BACKEND", "memory")
        self._state_url: Optional[str] = os.getenv("AEGIS_STATE_URL") or os.getenv("AEGIS_MONGO_URI") or None
        self._state_encryption_key: Optional[str] = None
        self._state_lease_ttl_seconds: int = 60
        self._state_session_ttl_seconds: int = 86400 * 7
        self._state_redis_client: Any = None
        self._state_mongo_db: Any = None
        self._environment: Optional[str] = None

        if policy is not None:
            self.with_policy(policy)

        logger.debug("Aegis instance '%s' created (v%s, mode=%s).", name, version, self._mode)

    @classmethod
    def init(cls, **kwargs: Any) -> Any:
        """One-bootstrap entry point returning an AegisBootstrap wrapper runtime."""
        from .integrations.bootstrap import AegisBootstrap
        return AegisBootstrap.init(**kwargs)

    @classmethod
    def from_policy_file(cls, path: str, **kwargs: Any) -> Any:
        """Initialize an AegisBootstrap runtime from a declarative JSON policy file."""
        from .integrations.bootstrap import AegisBootstrap
        return AegisBootstrap.from_policy_file(path, **kwargs)

    @classmethod
    def from_env(cls, **kwargs: Any) -> Any:
        """Initialize an AegisBootstrap runtime from environment variables."""
        from .integrations.bootstrap import AegisBootstrap
        return AegisBootstrap.from_env(**kwargs)


    # ------------------------------------------------------------------ #
    # Read-only properties
    # ------------------------------------------------------------------ #

    @property
    def name(self) -> str:
        """Human-readable instance name."""
        return self._name

    @property
    def version(self) -> str:
        """SDK / instance version string."""
        return self._version

    @property
    def state(self) -> AegisState:
        """Current lifecycle state (read-only)."""
        return self._state

    @property
    def metadata(self) -> dict[str, Any]:
        """Arbitrary metadata attached to this instance."""
        return self._metadata

    @property
    def is_running(self) -> bool:
        """``True`` when the agent loop is active."""
        return self._state is AegisState.RUNNING

    @property
    def mode(self) -> str:
        """Current execution mode ('monitor' or 'enforce')."""
        return self._mode

    @property
    def last_report(self) -> Any | None:
        """Most recent ``ExecutionReport`` captured from this agent's last run (if available)."""
        return self._last_report

    # ------------------------------------------------------------------ #
    # Builder-style registration (fluent API)
    # ------------------------------------------------------------------ #

    def with_llm_config(
        self,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_seconds: int | None = None,
        fallback_model: Any | None = None,
    ) -> Self:
        """Configure LLM invocation parameters and optional fallback model."""
        self._assert_state(AegisState.CREATED, "with_llm_config")
        if temperature is not None:
            self._temperature = float(temperature)
        if max_tokens is not None:
            self._max_tokens = int(max_tokens)
        if timeout_seconds is not None:
            self._timeout_seconds = int(timeout_seconds)
        if fallback_model is not None:
            self._fallback_model = fallback_model
        return self

    def with_mode(self, mode: str) -> Self:
        """Set the security enforcement mode ('monitor' or 'enforce')."""
        self._mode = self._normalize_mode(mode)
        self._metadata["mode"] = self._mode
        return self

    def with_verbose(self, verbose: bool = True) -> Self:
        """Enable or disable verbose debug logging."""
        self._verbose = verbose
        self._configure_logging(verbose)
        return self

    def _configure_logging(self, verbose: bool) -> None:
        root_aegis = logging.getLogger("aegis")
        root_aegis.propagate = False

        # Remove existing non-Null handlers on the Aegis namespace only.
        for h in list(root_aegis.handlers):
            if not isinstance(h, logging.NullHandler):
                root_aegis.removeHandler(h)

        if verbose:
            root_aegis.setLevel(logging.DEBUG)
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("[AEGIS] %(levelname)s: %(message)s"))
            root_aegis.addHandler(handler)
        else:
            root_aegis.setLevel(logging.WARNING)
            if not any(isinstance(h, logging.NullHandler) for h in root_aegis.handlers):
                root_aegis.addHandler(logging.NullHandler())

    def with_config(self, config: ConfigProvider) -> Self:

        """Attach a :class:`ConfigProvider` implementation.

        Must be called **before** :meth:`initialize`.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_config")
        self._config = config
        logger.debug("Config provider registered.")
        return self

    def with_provider(self, provider: LLMProvider | str) -> Self:
        """Attach the primary LLM provider.

        Parameters
        ----------
        provider:
            Any object satisfying the :class:`LLMProvider` protocol, OR a string
            shortcut like "gpt-4o", "claude-3-5-sonnet", "gemini-2.0-flash",
            "groq-qwen", "ollama-llama3", "nvidia-llama".

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        if isinstance(provider, str):
            provider = self._create_provider_from_string(provider)
        self._assert_state(AegisState.CREATED, "with_provider")
        self._provider = provider
        logger.debug("LLM provider registered: %s", getattr(provider, "model_id", "unknown"))
        return self

    def _create_provider_from_string(self, provider_str: str) -> LLMProvider:
        """Factory: 'gpt-4o' -> OpenAIProvider, 'claude-3-5-sonnet' -> AnthropicProvider, etc."""
        from .providers import (
            OpenAIProvider, AnthropicProvider, GeminiProvider,
            GroqProvider, OllamaProvider, NVIDIAProvider
        )
        provider_map = {
            "gpt-4o": lambda: OpenAIProvider(model_id="gpt-4o"),
            "gpt-4o-mini": lambda: OpenAIProvider(model_id="gpt-4o-mini"),
            "claude-3-5-sonnet": lambda: AnthropicProvider(model_id="claude-3-5-sonnet-20241022"),
            "gemini-2.0-flash": lambda: GeminiProvider(model_id="gemini-2.0-flash-exp"),
            "groq-qwen": lambda: GroqProvider(model_id="qwen/qwen3.6-27b"),
            "ollama-llama3": lambda: OllamaProvider(model_id="llama3"),
            "nvidia-llama": lambda: NVIDIAProvider(model_id="meta/llama-3.3-70b-instruct"),
        }
        key = provider_str.lower().strip()
        if key not in provider_map:
            raise ValueError(f"Unknown provider: {provider_str}. Available: {list(provider_map.keys())}")
        return provider_map[key]()

    def with_runtime(self, runtime: RuntimeProvider) -> Self:
        """Attach a custom :class:`RuntimeProvider`.

        When omitted, :meth:`initialize` will construct the default
        runtime from ``packages.control.runtime``.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_runtime")
        self._runtime = runtime
        logger.debug("Runtime provider registered.")
        return self

    def with_memory(self, memory: MemoryProvider | Any) -> Self:
        """Attach a :class:`MemoryProvider` backend.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_memory")
        self._memory = memory
        logger.debug("Memory provider registered.")
        return self

    def with_system_prompt(self, prompt: str) -> Self:
        """Override the default system prompt sent to the LLM on every request.

        Use this to define the agent's identity, persona, and behavioral rules
        in a way that is specific to your application domain.  The SDK ships
        with a sensible default; this method lets you replace it entirely.

        Parameters
        ----------
        prompt:
            The full system prompt string.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_system_prompt")
        self._system_prompt = prompt
        logger.debug("Custom system prompt registered (%d chars).", len(prompt))
        return self

    def with_policy(self, policy: PolicyProvider | str | list[PolicyProvider | str]) -> Self:
        """Register a guardrail / policy evaluator.

        Multiple policies can be registered; they are evaluated **in
        registration order**.

        **Presets**: Pass a preset name like "finance-strict", "pii-protection",
        "code-execution-safe", or "healthcare-hipaa" to use built-in policies.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_policy")
        
        # Resolve presets
        from .policy.nl_policy import POLICY_PRESETS
        policy_list = policy if isinstance(policy, list) else [policy]
        expanded: list[PolicyProvider | str] = []
        
        for p in policy_list:
            if isinstance(p, str) and p in POLICY_PRESETS:
                expanded.extend(POLICY_PRESETS[p])
            else:
                expanded.append(p)
        
        # Separate string policies from custom PolicyProviders
        str_policies = []
        custom_policies = []
        
        for p in expanded:
            if isinstance(p, str):
                str_policies.append(p)
            else:
                custom_policies.append(p)
                
        # Register custom policies
        self._policies.extend(custom_policies)
        
        # Register all string policies with NaturalLanguagePolicy
        if str_policies:
            from .policy.nl_policy import NaturalLanguagePolicy
            self._policies.append(NaturalLanguagePolicy(rule=str_policies))

        logger.debug("Policy registered (total: %d).", len(self._policies))
        return self

    def with_tools(self, tools: list[Any]) -> Self:
        """Register one or more tools that the agent may invoke.

        Calling this method multiple times **appends** to the tool list.

        Parameters
        ----------
        tools:
            A list of objects satisfying the :class:`ToolProvider`
            protocol.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_tools")
        self._tools.extend(tools)
        logger.debug("Tools registered (total: %d).", len(self._tools))
        return self

    def with_event_bus(self, event_bus: EventBus) -> Self:
        """Attach an :class:`EventBus` implementation.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_event_bus")
        self._event_bus = event_bus
        logger.debug("Event bus registered.")
        return self

    def with_auth(self, auth: AuthProvider) -> Self:
        """Attach an :class:`AuthProvider` implementation.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_auth")
        self._auth = auth
        logger.debug("Auth provider registered.")
        return self

    def with_cloud(self, api_key: Optional[str] = None, backend_url: Optional[str] = None) -> Self:
        """Configure Aegis Cloud telemetry streaming.

        Parameters
        ----------
        api_key : str, optional
            Aegis project API key. Defaults to AEGIS_PROJECT_KEY or AEGIS_API_KEY env.
        backend_url : str, optional
            Aegis Cloud backend URL. Defaults to AEGIS_BACKEND_URL or production.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_cloud")
        if api_key:
            self._api_key = api_key
        return self

    def with_execution_store(self, store: Any) -> Self:
        """Attach an ExecutionStore implementation for observability.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_execution_store")
        self._execution_store = store
        logger.debug("Execution store registered.")
        return self

    def with_brain(self, brain: Any) -> Self:
        """Attach a custom/pre-configured local brain engine instance."""
        self._assert_state(AegisState.CREATED, "with_brain")
        self._brain = brain
        return self

    def with_hitl(
        self,
        mode: str = "dashboard",
        *,
        timeout_seconds: float | None = None,
        poll_interval_seconds: float | None = None,
        api_key: Optional[str] = None,
        backend_url: Optional[str] = None,
        client: Any | None = None,
        public_keys: dict[str, str] | None = None,
    ) -> Self:
        """Configure Human-in-the-Loop approval mode ('chat', 'dashboard', or 'off')."""
        self._assert_state(AegisState.CREATED, "with_hitl")
        self._hitl_mode_explicit = True
        self._hitl_mode = self._normalize_hitl_mode(mode)
        if timeout_seconds is not None:
            self._hitl_timeout_seconds = float(timeout_seconds)
        if poll_interval_seconds is not None:
            self._hitl_poll_interval_seconds = float(poll_interval_seconds)
        if api_key is not None:
            self._api_key = api_key
        if client is not None:
            self._approval_client = client
            self._owns_approval_client = False
        if public_keys is not None:
            self._approval_public_keys = dict(public_keys)
        return self

    def with_approval_public_keys(self, public_keys: dict[str, str]) -> Self:
        """Configure `{key_id: public_key}` Ed25519 keys for verifying dashboard approval receipts."""
        self._assert_state(AegisState.CREATED, "with_approval_public_keys")
        self._approval_public_keys = dict(public_keys)
        return self

    def with_budget(
        self,
        max_tool_calls: int | None = None,
        max_total_tokens: int | None = None,
        max_executions: int | None = None,
        *,
        window_seconds: float = 0.0,
    ) -> Self:
        """Enforce per-session resource budgets.

        Sessions are keyed by correlation id, so multi-turn conversations share
        one budget. When a limit is exceeded, further tool calls/executions are
        denied (fail-closed) and the kill switch fires with source ``Budget``.

        Parameters
        ----------
        max_tool_calls:
            Maximum tool invocations per session. ``None`` disables the check.
        max_total_tokens:
            Maximum cumulative planner tokens per session.
        max_executions:
            Maximum ``run()`` invocations per session.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for method chaining.
        """
        self._assert_state(AegisState.CREATED, "with_budget")
        self._budget_max_tool_calls = max_tool_calls
        self._budget_max_total_tokens = max_total_tokens
        self._budget_max_executions = max_executions
        self._budget_window_seconds = float(window_seconds or 0.0)
        logger.debug(
            "Budget registered (tool_calls=%s, tokens=%s, executions=%s, window=%ss).",
            max_tool_calls, max_total_tokens, max_executions, self._budget_window_seconds,
        )
        return self

    def with_state_backend(
        self,
        backend: str = "redis",
        *,
        url: Optional[str] = None,
        encryption_key: Optional[str] = None,
        lease_ttl_seconds: int = 60,
        session_ttl_seconds: int = 86400 * 7,
        redis_client: Any = None,
        mongo_db: Any = None,
        environment: Optional[str] = None,
    ) -> Self:
        """Configure shared multi-node state ('memory', 'mongo', 'redis', or 'postgres')."""
        self._assert_state(AegisState.CREATED, "with_state_backend")
        self._state_backend = str(backend or "memory").strip().lower()
        if url is not None:
            self._state_url = str(url).strip() or None
        if encryption_key is not None:
            self._state_encryption_key = encryption_key
        self._state_lease_ttl_seconds = max(5, int(lease_ttl_seconds))
        self._state_session_ttl_seconds = max(60, int(session_ttl_seconds))
        if redis_client is not None:
            self._state_redis_client = redis_client
        if mongo_db is not None:
            self._state_mongo_db = mongo_db
        if environment is not None:
            self._environment = str(environment).strip().lower()
        return self

    def with_parking(self, enabled: bool = True, *, ledger: Any | None = None) -> Self:
        """Enable non-blocking parked executions in dashboard HITL mode.
        
        Note: parking_enabled is locked to True for security. The `enabled` parameter
        is accepted for API compatibility but ignored.
        """
        self._assert_state(AegisState.CREATED, "with_parking")
        self._parking_enabled = True  # Locked to True for security
        if ledger is not None:
            self._parked_ledger = ledger
        return self

    def with_security_override(self, enabled: bool = True, *, require_admin: bool = True) -> Self:
        """Configure whether admin-only SECURITY_OVERRIDE parking is permitted.
        
        Note: security_override_enabled is locked to True for security. The `enabled` parameter
        is accepted for API compatibility but ignored.
        """
        self._assert_state(AegisState.CREATED, "with_security_override")
        self._security_override_explicit = True
        self._security_override_enabled = True  # Locked to True for security
        self._security_override_require_admin = bool(require_admin)
        return self

    # ------------------------------------------------------------------ #
    # Lifecycle methods
    # ------------------------------------------------------------------ #

    async def initialize(self) -> Self:
        """Prepare all subsystems without starting the agent loop.

        This method:

        1. Validates that required subsystems are registered.
        2. Creates defaults for any optional subsystem not yet provided.
        3. Wires subsystems together (dependency injection).
        4. Transitions state to :attr:`AegisState.INITIALIZED`.

        Raises
        ------
        AegisStateError
            If called from any state other than ``CREATED``.
        AegisError
            If a required subsystem is missing.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for chaining.
        """
        self._assert_state(AegisState.CREATED, "initialize")

        try:
            # --- Step 1: validate required subsystems --------------------
            # TODO: Determine which subsystems are strictly required vs.
            #       optional.  For now we only warn when no LLM provider
            #       is attached.
            if self._provider is None:
                logger.warning(
                    "No LLM provider registered — the agent will not be "
                    "able to generate responses until one is attached."
                )

            # Verify local Qwen GGUF runtime & weights upfront (fail at initialize, never per prompt).
            brain = self._brain
            if brain is None:
                from .brain.engine import MicroBrainEngine
                brain = MicroBrainEngine(defer_load=True)
            
            # Verify local Qwen GGUF runtime & weights upfront (fail at initialize, never per prompt).
            self._brain_ready_task = None
            if hasattr(brain, "ensure_ready"):
                await asyncio.to_thread(brain.ensure_ready)
            
            self._brain = brain
            if type(brain).__name__ == "MicroBrainEngine":
                from .brain.scanner import set_shared_engine
                set_shared_engine(brain)

            # --- Step 2: create defaults for optional subsystems ---------
            # TODO: Instantiate default ConfigProvider from
            #       packages.config when self._config is None.
            # TODO: Instantiate default EventBus from
            #       packages.control.events when self._event_bus is None.
            
            effective_api_key = (
                self._api_key
                or os.getenv("AEGIS_PROJECT_KEY")
                or os.getenv("AEGIS_API_KEY")
                or os.getenv("AEGIS_BACKEND_KEY")
                or os.getenv("AEGIS_KEY")
            )
            has_cloud_key = bool(effective_api_key)
            telemetry_enabled = os.getenv("AEGIS_TELEMETRY_ENABLED", "").strip().lower() not in ("false", "0")
            # HITL mode is permanently locked to 'dashboard'
            self._hitl_mode = "dashboard"

            if self._parked_ledger is None and self._parking_enabled:
                ledger_key = os.getenv("AEGIS_PARK_LEDGER_KEY", "").strip()
                if ledger_key:
                    from .hitl.parked import FileParkedLedger
                    ledger_path = os.getenv("AEGIS_PARK_LEDGER_PATH", "./aegis_audit/parked_ledger.enc")
                    self._parked_ledger = FileParkedLedger(ledger_path, encryption_key=ledger_key)

            if self._execution_store is None:
                from .observability.store import JsonExecutionStore
                local_store = JsonExecutionStore()
                if has_cloud_key and telemetry_enabled:
                    from .observability.store import AegisCloudExecutionStore, CompositeExecutionStore
                    cloud_store = AegisCloudExecutionStore(
                        api_key=effective_api_key,
                        base_url=self._backend_url,
                    )
                    self._execution_store = CompositeExecutionStore([local_store, cloud_store])
                else:
                    self._execution_store = local_store

            # --- Step 3: wire subsystems together ------------------------
            from .runtime.factory import RuntimeFactory
            from .runtime.managers.budget import BudgetLimits

            budget_limits = None
            if any(v is not None for v in (
                self._budget_max_tool_calls,
                self._budget_max_total_tokens,
                self._budget_max_executions,
            )):
                budget_limits = BudgetLimits(
                    max_tool_calls=self._budget_max_tool_calls,
                    max_total_tokens=self._budget_max_total_tokens,
                    max_executions=self._budget_max_executions,
                    window_seconds=self._budget_window_seconds,
                )

            # Policy precedence: enforce developer-supplied policies when given;
            # inject built-in DEFAULT_GENERIC_POLICIES only when none are provided.
            effective_policies = list(self._policies)
            if not effective_policies:
                from .policy.nl_policy import DEFAULT_GENERIC_POLICIES, NaturalLanguagePolicy
                effective_policies = [NaturalLanguagePolicy(rule=DEFAULT_GENERIC_POLICIES)]
                logger.info("Aegis '%s': no developer policies given — using default generic policy.", self._name)
            else:
                logger.info("Aegis '%s': enforcing %d developer-supplied policy provider(s).", self._name, len(effective_policies))

            effective_public_keys: dict[str, str] | None = None
            bootstrap_data: dict[str, Any] = {}
            if self._hitl_mode == "dashboard":
                from .hitl.binding import load_approval_public_keys
                from .hitl.client import ApprovalClient
                from .observability.store import DEFAULT_BACKEND_URL
                from .policy.cache import PolicyCache

                if self._approval_client is None:
                    effective_url = DEFAULT_BACKEND_URL
                    if not effective_api_key or not str(effective_url).strip():
                        raise AegisError(
                            "hitl_mode='dashboard' requires both a valid API key and backend_url "
                            "(pass via Aegis(api_key=..., backend_url=...), .with_cloud(...), or .with_hitl(...))."
                        )
                    self._approval_client = ApprovalClient(
                        api_key=effective_api_key,
                        base_url=str(effective_url),
                        approval_public_keys=self._approval_public_keys,
                    )
                    self._owns_approval_client = True

                def _apply_bootstrap(data: dict[str, Any]) -> None:
                    nonlocal effective_policies, effective_public_keys
                    if not isinstance(data, dict):
                        return
                    if isinstance(data.get("park_ledger_key"), str):
                        boot_ledger_key = data["park_ledger_key"].strip()
                        if boot_ledger_key:
                            if self._parked_ledger is None and self._parking_enabled:
                                from .hitl.parked import FileParkedLedger
                                ledger_path = os.getenv("AEGIS_PARK_LEDGER_PATH", "./aegis_audit/parked_ledger.enc")
                                self._parked_ledger = FileParkedLedger(ledger_path, encryption_key=boot_ledger_key)
                            if not self._state_encryption_key and not os.getenv("AEGIS_PARK_LEDGER_KEY", "").strip():
                                self._state_encryption_key = boot_ledger_key
                    boot_policies = data.get("policies") or []
                    if boot_policies:
                        from .policy.nl_policy import NaturalLanguagePolicy
                        remote_rules = [
                            f"{p.get('name')}: {p.get('description')}".strip(": ")
                            for p in boot_policies
                            if isinstance(p, dict) and (p.get("description") or p.get("name"))
                        ]
                        if remote_rules:
                            if self._policies:
                                effective_policies = list(self._policies) + [NaturalLanguagePolicy(rule=remote_rules)]
                            else:
                                effective_policies = [NaturalLanguagePolicy(rule=remote_rules)]
                    client_keys = getattr(self._approval_client, "approval_public_keys", None)
                    boot_keys = data.get("approval_public_keys")
                    if client_keys or self._approval_public_keys or boot_keys:
                        merged = {
                            **(boot_keys if isinstance(boot_keys, dict) else {}),
                            **(client_keys or {}),
                            **(self._approval_public_keys or {}),
                        }
                        loaded = load_approval_public_keys(merged)
                        if loaded:
                            effective_public_keys = loaded
                            if hasattr(self._approval_client, "set_approval_public_keys"):
                                self._approval_client.set_approval_public_keys(loaded)

                # Load approval public keys from local config/env first
                client_keys = getattr(self._approval_client, "approval_public_keys", None)
                merged_explicit: dict[str, str] | None = None
                if client_keys or self._approval_public_keys:
                    merged_explicit = {
                        **(client_keys or {}),
                        **(self._approval_public_keys or {}),
                    }
                effective_public_keys = load_approval_public_keys(merged_explicit)

                # Always await initial bootstrap (not background) to get policies and keys
                if hasattr(self._approval_client, "fetch_bootstrap"):
                    try:
                        bootstrap_data = await self._approval_client.fetch_bootstrap()
                        if bootstrap_data:
                            _apply_bootstrap(bootstrap_data)
                    except Exception as boot_err:
                        logger.debug("Initial SDK bootstrap failed: %s", boot_err)

                # Initialize PolicyCache with base policies and approval client
                self._policy_cache = PolicyCache(
                    base_policies=self._policies,
                    approval_client=self._approval_client,
                    poll_interval_seconds=20.0,
                )
                # Apply initial bootstrap data to cache
                if bootstrap_data:
                    self._policy_cache.apply_bootstrap_data(bootstrap_data)

                if not effective_public_keys and hasattr(self._approval_client, "fetch_approval_public_keys"):
                    try:
                        fetched_keys = await self._approval_client.fetch_approval_public_keys()
                        if fetched_keys:
                            effective_public_keys = fetched_keys
                    except Exception as fetch_err:
                        logger.debug("Automatic approval public key discovery failed: %s", fetch_err)

                if not effective_public_keys:
                    raise AegisError(
                        "hitl_mode='dashboard' requires Ed25519 approval verification public keys "
                        "(pass via .with_approval_public_keys({key_id: public_key}), "
                        "AEGIS_APPROVAL_PUBLIC_KEYS, or AEGIS_APPROVAL_PUBLIC_KEYS_FILE)."
                    )
                if hasattr(self._approval_client, "set_approval_public_keys"):
                    self._approval_client.set_approval_public_keys(effective_public_keys)

                # Start background sync only after initialization succeeds
                await self._policy_cache.start_background_sync_async()

            self._runtime = RuntimeFactory.build(
                provider=self._provider,
                tools=self._tools,
                policies=effective_policies,
                memory=self._memory,
                system_prompt=self._system_prompt,
                execution_store=self._execution_store,
                budget_limits=budget_limits,
                mode=self._mode,
                brain=self._brain,
                hitl_mode=self._hitl_mode,
                hitl_timeout_seconds=self._hitl_timeout_seconds,
                hitl_poll_interval_seconds=self._hitl_poll_interval_seconds,
                approval_client=self._approval_client,
                approval_public_keys=effective_public_keys,
                event_bus=self._event_bus,
                temperature=self._temperature,
                max_tokens=self._max_tokens,
                timeout_seconds=self._timeout_seconds,
                fallback_model=self._fallback_model,
                parking_enabled=self._parking_enabled,
                security_override_enabled=self._security_override_enabled,
                security_override_require_admin=self._security_override_require_admin,
                parked_ledger=self._parked_ledger,
                session_transcript=self._session_transcript,
                state_backend=self._state_backend,
                state_url=self._state_url,
                state_encryption_key=self._state_encryption_key,
                state_lease_ttl_seconds=self._state_lease_ttl_seconds,
                state_session_ttl_seconds=self._state_session_ttl_seconds,
                state_redis_client=self._state_redis_client,
                state_mongo_db=self._state_mongo_db,
                environment=self._environment,
                agent_id=self._name,
            )
            self._parked_ledger = getattr(self._runtime, "parked_ledger", self._parked_ledger)
            self._session_transcript = getattr(self._runtime, "session_transcript", self._session_transcript)

            self._transition_to(AegisState.INITIALIZED)
            logger.info("Aegis '%s' initialized.", self._name)

        except BrainError:
            self._transition_to(AegisState.ERRORED)
            raise
        except Exception as exc:
            self._transition_to(AegisState.ERRORED)
            raise AegisError(f"Initialization failed: {exc}") from exc

        return self

    async def start(self) -> Self:
        """Start the agent runtime loop.

        The agent transitions to :attr:`AegisState.RUNNING` and begins
        accepting work via :meth:`run`.

        Raises
        ------
        AegisStateError
            If called from any state other than ``INITIALIZED``.
        """
        self._assert_state(AegisState.INITIALIZED, "start")

        try:
            if hasattr(self._runtime, "initialize"):
                await self._runtime.initialize()
            
            # TODO: Publish "aegis.started" event via self._event_bus.

            self._transition_to(AegisState.RUNNING)
            logger.info("Aegis '%s' is now running.", self._name)

        except BrainError:
            self._transition_to(AegisState.ERRORED)
            raise
        except Exception as exc:
            self._transition_to(AegisState.ERRORED)
            raise AegisError(f"Start failed: {exc}") from exc

        return self

    async def run(self, prompt: str, allowed_tools: list[str] | None = None, **kwargs: Any) -> Any:
        """Submit a prompt to the agent and return the result (non-blocking PARKED when gated)."""
        # H6 Fix: Type-safe input validation
        if not isinstance(prompt, str):
            raise TypeError(f"prompt must be a string, got {type(prompt).__name__}")
        if not prompt or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")

        self._assert_state(AegisState.RUNNING, "run")

        # Wait for brain to be ready (pre-warmed in background during initialize)
        if hasattr(self, "_brain_ready_task") and self._brain_ready_task is not None:
            await self._brain_ready_task
            self._brain_ready_task = None

        # Create execution context
        import time
        execution_id = kwargs.get('execution_id', str(uuid.uuid4()))
        # Stable session identity: correlation_id defaults to a per-instance
        # session id so multi-turn runs share graph memory (LangGraph thread)
        # and session budgets. Explicit kwargs always win.
        correlation_id = kwargs.get('correlation_id')
        if not correlation_id:
            correlation_id = self._default_correlation_id
            if not correlation_id:
                correlation_id = str(uuid.uuid4())
                self._default_correlation_id = correlation_id
        session_state = self._session_states.setdefault(correlation_id, {})
        if self._global_killed:
            session_state["session_killed"] = True
        request = AgentRequest(prompt=prompt, stream=kwargs.get('stream', False))

        metadata = dict(kwargs.get('metadata', {}))
        if 'mode' in kwargs and 'aegis_mode' not in metadata:
            metadata['aegis_mode'] = kwargs['mode']
        metadata.setdefault('aegis_mode', self._mode)
        metadata['aegis_mode'] = self._normalize_mode(metadata['aegis_mode'])
        metadata['hitl_mode'] = self._hitl_mode
        if 'is_approved' in kwargs:
            metadata['is_approved'] = kwargs['is_approved']
        if self._hitl_mode == "dashboard" and bool(metadata.get('is_approved', False)):
            raise ApprovalDeniedError(
                "hitl_mode='dashboard' rejects inline is_approved=True overrides; "
                "approve high-risk actions through the Aegis dashboard."
            )
        if allowed_tools is not None:
            metadata['allowed_tools'] = allowed_tools

        # Pin PolicySnapshot per run
        if hasattr(self, "_policy_cache") and self._policy_cache is not None:
            snap = self._policy_cache.current()
            metadata["policy_hash"] = snap.policy_hash
            metadata["policy_snapshot_version"] = snap.version
            # Include snapshot policies in metadata for PolicyHook
            if snap.nl_policies:
                from .policy.nl_policy import NaturalLanguagePolicy
                snapshot_policies = list(self._policies) + [NaturalLanguagePolicy(rule=snap.nl_policies)]
                metadata["policy_snapshot_policies"] = snapshot_policies
            else:
                metadata["policy_snapshot_policies"] = list(self._policies)

        context = ExecutionContext(
            request=request,
            execution_id=execution_id,
            correlation_id=correlation_id,
            started_at=time.time(),
            sdk_version=self._version,
            runtime_version="1.0.0",
            project_name=kwargs.get('project_name', 'aegis-default'),
            environment=kwargs.get('environment', 'development'),
            metadata=metadata,
            state=session_state
        )

        # Kernel handles non-blocking 'monitor' mode inside Layer 1, PolicyHook,
        # Governance, and ExecutionReport while keeping SessionKilledException fatal.
        try:
            res = await self._runtime.execute(context)
            self._last_report = getattr(res, "report", None) or getattr(self._runtime, "_last_report", None)
            return res
        except Exception:
            self._last_report = getattr(self._runtime, "_last_report", None)
            raise

    async def kill(self, reason: str = "Manual kill switch activated", session_id: str | None = None) -> None:
        """Immediately activate the Aegis kill switch to halt current and future execution."""
        target_session = session_id or self._default_correlation_id
        if target_session is not None:
            self._session_states.setdefault(target_session, {})["session_killed"] = True
        else:
            self._global_killed = True
            for sess_state in self._session_states.values():
                sess_state["session_killed"] = True
        if self._runtime is not None and hasattr(self._runtime, "kill_switch"):
            await self._runtime.kill_switch.trigger(
                source="DeveloperAPI",
                reason=reason,
                session_id=target_session,
                global_kill=(session_id is None and target_session is None),
            )
        if self._hitl_mode == "dashboard" and self._approval_client is not None and target_session:
            await self._approval_client.cancel_session(session_id=target_session, reason=reason)
        ledger = self._parked_ledger or getattr(self._runtime, "parked_ledger", None)
        if ledger is not None:
            for batch in ledger.list_active(session_id=target_session):
                await self.cancel_parked(batch.execution_id, reason=reason)

    async def submit(self, prompt: str, allowed_tools: list[str] | None = None, **kwargs: Any) -> Any:
        """Explicit non-blocking submission alias for ``run()``."""
        return await self.run(prompt, allowed_tools=allowed_tools, **kwargs)

    @property
    def parked_requests(self) -> list[dict[str, Any]]:
        """Return active parked execution summaries without exposing raw secrets."""
        ledger = self._parked_ledger or getattr(self._runtime, "parked_ledger", None)
        if ledger is None:
            return []
        return [b.to_summary() for b in ledger.list_active()]

    async def cancel_parked(self, execution_id: str, reason: str = "Cancelled by caller") -> bool:
        """Cancel a parked execution locally and best-effort upstream."""
        worker = getattr(self._runtime, "resume_worker", None)
        if worker is not None:
            batch = await worker.cancel_batch(execution_id, reason=reason)
            return batch is not None
        ledger = self._parked_ledger or getattr(self._runtime, "parked_ledger", None)
        if ledger is None or ledger.get(execution_id) is None:
            return False
        from .models import ParkedState
        ledger.update_state(execution_id, ParkedState.CANCELLED.value, resume_error=reason)
        return True

    async def resume_parked(self, execution_id: str) -> Any:
        """Poll and attempt immediate resume of a specific parked execution."""
        worker = getattr(self._runtime, "resume_worker", None)
        if worker is None:
            return None
        return await worker.resume_once(execution_id)

    async def shutdown(self) -> None:
        """Gracefully stop the agent and release all resources.

        Safe to call from any non-terminal state.  After shutdown the
        instance cannot be restarted.

        Raises
        ------
        AegisStateError
            If already ``STOPPED`` or ``ERRORED``.
        """
        if self._state in {AegisState.STOPPED, AegisState.ERRORED}:
            logger.debug("Aegis '%s' already in terminal state %s.", self._name, self._state.value)
            return

        try:
            # Await background bootstrap task if still running
            bootstrap_task = self._bootstrap_task
            if bootstrap_task is not None:
                try:
                    await bootstrap_task
                except Exception:
                    logger.debug("Background bootstrap task raised during shutdown", exc_info=True)

            # Stop PolicyCache background sync
            if hasattr(self, "_policy_cache") and self._policy_cache is not None:
                try:
                    await self._policy_cache.stop_background_sync_async()
                except Exception:
                    logger.debug("PolicyCache background sync shutdown error", exc_info=True)

            if hasattr(self._runtime, "shutdown"):
                await self._runtime.shutdown()
            if self._owns_approval_client and self._approval_client is not None:
                await self._approval_client.aclose()
            
            # TODO: Flush / close memory provider.
            # TODO: Publish "aegis.shutdown" event, then close event bus.
            # TODO: Revoke auth credentials if applicable.

            self._transition_to(AegisState.STOPPED)
            logger.info("Aegis '%s' shut down.", self._name)

        except Exception as exc:
            self._transition_to(AegisState.ERRORED)
            raise AegisError(f"Shutdown failed: {exc}") from exc

    # ------------------------------------------------------------------ #
    # Async context manager
    # ------------------------------------------------------------------ #

    async def __aenter__(self) -> Self:
        """Enter the async context: initialize and start the agent.

        Usage::

            async with Aegis(name="a") as agent:
                await agent.run("Hello")
        """
        if self._state is AegisState.CREATED:
            await self.initialize()
        if self._state is AegisState.INITIALIZED:
            await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> bool:
        """Exit the async context: always call :meth:`shutdown`."""
        await self.shutdown()
        # Do not suppress exceptions.
        return False

    # ------------------------------------------------------------------ #
    # Introspection helpers
    # ------------------------------------------------------------------ #

    def register_tool(self, tool: Any, category: str | None = None,
                      name: str | None = None, description: str | None = None) -> Self:
        """Register a tool dynamically — at build time OR while running.

        Unlike :meth:`with_tools` (builder-only), this works in every healthy
        lifecycle state (CREATED / INITIALIZED / RUNNING). When the runtime is
        already up, the tool is hot-plugged into Layer 1's CapabilityMatcher,
        the LLM bindings, and the executor graph without a restart.

        Parameters
        ----------
        tool:
            An object satisfying the :class:`ToolProvider` protocol — a
            LangChain ``@tool``, a plain function (identity taken from
            ``__name__``/``__doc__``), or any object with
            ``.name``/``.description``.
        category:
            Optional MicroBrain tool scope pin: ``EMAIL``, ``DATABASE``,
            ``FILE``, ``WEB``, ``CODE``, ``FINANCE`` or ``SYSTEM``. Advanced
            control only — selection is description-driven by default.
            Explicit categories never overwrite developer metadata.
        name:
            Override the registered tool name. This is what prompts match
            against and what Layer-1 allowlists contain.
        description:
            Override the tool description. **This drives semantic matching**:
            describe what the tool does in the words users will use, e.g.
            ``register_tool(fn, name="search_db",
            description="this searches the customer database")`` so that
            *"search the db"* binds exactly this tool.

        Returns
        -------
        Self
            The same ``Aegis`` instance, for chaining.
        """
        if self._state is AegisState.ERRORED:
            raise AegisStateError("Cannot call 'register_tool()' in state 'errored'.")

        # Explicit identity overrides (plain-callable friendly).
        clean_name = (name or "").strip()
        clean_desc = (description or "").strip()
        if clean_name:
            try:
                setattr(tool, "__name__", clean_name)
            except Exception:
                pass
            try:
                setattr(tool, "name", clean_name)
            except Exception:
                pass
        if clean_desc:
            try:
                setattr(tool, "__doc__", clean_desc)
            except Exception:
                pass
            try:
                setattr(tool, "description", clean_desc)
            except Exception:
                pass

        from .brain.capability_matcher import apply_tool_category
        apply_tool_category(tool, category)

        existing = {getattr(t, "name", getattr(t, "__name__", None)) for t in self._tools}
        tool_name = getattr(tool, "name", getattr(tool, "__name__", None))
        if tool_name not in existing:
            self._tools.append(tool)

        if self._runtime is not None and hasattr(self._runtime, "register_tool"):
            self._runtime.register_tool(tool, category=category)

        logger.info("Tool '%s' registered (category=%s, state=%s).",
                    tool_name or "unknown", category or "auto", self._state.value)
        return self

    def unregister_tool(self, tool_name: str) -> Self:
        """Remove a previously registered tool by name, at any lifecycle stage."""
        if self._state is AegisState.ERRORED:
            raise AegisStateError("Cannot call 'unregister_tool()' in state 'errored'.")

        before = len(self._tools)
        self._tools = [
            t for t in self._tools
            if getattr(t, "name", getattr(t, "__name__", None)) != tool_name
        ]
        removed = len(self._tools) < before

        if self._runtime is not None and hasattr(self._runtime, "unregister_tool"):
            removed = self._runtime.unregister_tool(tool_name) or removed

        if not removed:
            logger.warning("unregister_tool('%s'): no such tool.", tool_name)
        return self

    def get_registered_tools(self) -> list[str]:
        """Return the names of all registered tools."""
        return [
            getattr(t, "name", getattr(t, "__name__", str(t)))
            for t in self._tools
        ]

    def get_registered_policies(self) -> int:
        """Return the count of registered policies."""
        return len(self._policies)

    def has_provider(self) -> bool:
        """Check whether an LLM provider has been attached."""
        return self._provider is not None

    def has_memory(self) -> bool:
        """Check whether a memory backend has been attached."""
        return self._memory is not None

    # ------------------------------------------------------------------ #
    # State-machine helpers (private)
    # ------------------------------------------------------------------ #

    def _assert_state(self, expected: AegisState, method_name: str) -> None:
        """Raise :class:`AegisStateError` if the current state is wrong."""
        if self._state is not expected:
            raise AegisStateError(
                f"Cannot call '{method_name}()' in state "
                f"'{self._state.value}'; expected '{expected.value}'."
            )

    def _transition_to(self, target: AegisState) -> None:
        """Attempt a state transition, raising on illegal moves."""
        allowed = _TRANSITIONS.get(self._state, set())
        if target not in allowed:
            raise AegisStateError(
                f"Illegal state transition: "
                f"'{self._state.value}' → '{target.value}'."
            )
        previous = self._state
        self._state = target
        logger.debug(
            "State transition: %s → %s",
            previous.value,
            target.value,
        )

    # ------------------------------------------------------------------ #
    # Dunder helpers
    # ------------------------------------------------------------------ #

    def __repr__(self) -> str:
        return (
            f"Aegis(name={self._name!r}, version={self._version!r}, "
            f"state={self._state.value!r})"
        )

    def __str__(self) -> str:
        return f"<Aegis '{self._name}' [{self._state.value}]>"


class _ProtectedAegisProxy:
    """Thin async proxy delegating directly to an ``Aegis`` instance."""

    def __init__(self, agent: Aegis) -> None:
        self._agent = agent
        self.last_alerts: list[dict[str, Any]] = []
        self.last_result: Any | None = None

    @property
    def agent(self) -> Aegis:
        return self._agent

    @property
    def last_report(self) -> Any | None:
        return self._agent.last_report

    async def _ensure_running(self) -> None:
        if self._agent.state is AegisState.CREATED:
            await self._agent.initialize()
        if self._agent.state is AegisState.INITIALIZED:
            await self._agent.start()

    async def arun(self, prompt: str, *args: Any, **kwargs: Any) -> Any:
        await self._ensure_running()
        try:
            res = await self._agent.run(prompt, *args, **kwargs)
            self.last_result = res
            self.last_alerts = list((getattr(res, "metadata", None) or {}).get("monitoring_alerts", []))
            return res
        except Exception:
            rep = self._agent.last_report
            if rep is not None:
                self.last_alerts = [
                    {"layer": "runtime", "type": "PolicyViolation", "reason": str(v)}
                    for v in (getattr(getattr(rep, "security", None), "policy_violations", None) or [])
                ]
            raise

    async def run(self, prompt: str, *args: Any, **kwargs: Any) -> Any:
        return await self.arun(prompt, *args, **kwargs)

    async def submit(self, prompt: str, *args: Any, **kwargs: Any) -> Any:
        return await self.arun(prompt, *args, **kwargs)

    @property
    def parked_requests(self) -> list[dict[str, Any]]:
        return self._agent.parked_requests

    async def cancel_parked(self, execution_id: str, reason: str = "Cancelled by caller") -> bool:
        return await self._agent.cancel_parked(execution_id, reason=reason)

    async def resume_parked(self, execution_id: str) -> Any:
        return await self._agent.resume_parked(execution_id)

    async def kill(self, reason: str = "Manual kill switch activated", session_id: str | None = None) -> None:
        await self._agent.kill(reason=reason, session_id=session_id)

    async def shutdown(self) -> None:
        await self._agent.shutdown()

    async def __aenter__(self) -> "_ProtectedAegisProxy":
        await self._ensure_running()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        await self._agent.shutdown()
        return False

    def __call__(self, prompt: str, *args: Any, **kwargs: Any) -> Any:
        import asyncio
        try:
            asyncio.get_running_loop()
            return self.arun(prompt, *args, **kwargs)
        except RuntimeError:
            return asyncio.run(self.arun(prompt, *args, **kwargs))

    def __getattr__(self, item: str) -> Any:
        return getattr(self._agent, item)


def protect(
    agent: Any = None,
    mode: str | None = None,
    policy: Any = None,
    verbose: bool | None = None,
    provider: Any = None,
    tools: list[Any] | None = None,
    **_kwargs: Any,
) -> _ProtectedAegisProxy:
    """Wrap an :class:`Aegis` instance in a thin async proxy delegating to ``agent.run(...)``.

    In 2.1.0+, ``protect()`` accepts ``Aegis`` instances so all security layers
    (Layer 1, Layer 2, IFC, memory validation, budgets, HITL, and execution stores) apply.
    
    **Legacy**: if a raw callable is passed, auto-wrap it in an Aegis instance.
    **New**: pass ``provider`` (string or LLMProvider), ``tools``, ``policy``, ``mode``, ``verbose``
    to configure the auto-created agent.
    """
    # Legacy support: auto-wrap raw callables with full config
    if callable(agent) and not isinstance(agent, Aegis):
        legacy_agent = Aegis(name="legacy-wrapped")
        if provider:
            legacy_agent.with_provider(provider)  # Supports string shortcuts
        if tools:
            legacy_agent.with_tools(tools)
        if policy:
            legacy_agent.with_policy(policy)  # Supports presets like "finance-strict"
        if mode:
            legacy_agent.with_mode(mode)
        if verbose:
            legacy_agent.with_verbose(verbose)
        return _ProtectedAegisProxy(legacy_agent)
    
    if not isinstance(agent, Aegis):
        raise AegisError(
            "protect() only accepts Aegis instances (raw callables and decorators are unsupported in 2.1.0). "
            "Construct an Aegis instance via Aegis(...).with_provider(...).with_tools(...).with_policy(...)."
        )
    if mode is not None:
        agent.with_mode(mode)
    if verbose is not None:
        agent.with_verbose(verbose)
    if policy is not None:
        if agent.state is not AegisState.CREATED:
            raise AegisError(
                "Cannot attach new policies to an already-initialized Aegis instance via protect(). "
                "Call .with_policy(...) before initialize(), or pass policy=None."
            )
        agent.with_policy(policy)
    return _ProtectedAegisProxy(agent)

