"""A1 — One-Bootstrap Easy-Integrate Runtime (`Aegis.init(...)`)."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import logging
import os
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from ..governance.ifc import IFCContext
from ..layers.layer1.exceptions import MemoryValidationError
from ..observability.store import AegisCloudExecutionStore, CompositeExecutionStore, JsonExecutionStore
from ..policy.file_policy import FilePolicySet
from .llm_wrapper import WrappedLLM, validate_memory_history
from .tool_wrapper import WrappedToolRunner

_SESSION_IFC: ContextVar[Optional[IFCContext]] = ContextVar("aegis_session_ifc", default=None)

logger = logging.getLogger("aegis.integrations.bootstrap")


class AegisBootstrap:
    """Single-bootstrap Aegis runtime for wrapping LLMs, agents, and tool runners."""

    def __init__(
        self,
        *,
        policy_set: Optional[FilePolicySet] = None,
        api_key: Optional[str] = None,
        backend_url: Optional[str] = None,
        data_mode: str = "metadata_only",
        mode: Optional[str] = None,
        execution_store: Any = None,
        approval_client: Any = None,
        receipt_verifier: Optional[Callable[[dict[str, Any], dict[str, Any]], bool]] = None,
        analyzer: Optional[Callable[[str, list[str]], dict[str, Any]]] = None,
        local_audit_dir: Optional[str] = None,
    ) -> None:
        self.policy_set = policy_set or FilePolicySet.default()
        self.data_mode = (data_mode or os.getenv("AEGIS_DATA_MODE") or "metadata_only").strip().lower()
        self.mode = mode.strip().lower() if isinstance(mode, str) and mode.strip() else None
        self.approval_client = approval_client
        self.receipt_verifier = receipt_verifier
        self.analyzer = analyzer
        self._default_ifc = IFCContext()

        if execution_store is not None:
            self.execution_store = execution_store
            self.cloud_store = execution_store if isinstance(execution_store, AegisCloudExecutionStore) else None
        else:
            local_store = JsonExecutionStore(directory=local_audit_dir)
            effective_key = (
                api_key
                or os.getenv("AEGIS_PROJECT_KEY")
                or os.getenv("AEGIS_API_KEY")
                or os.getenv("AEGIS_BACKEND_KEY")
                or os.getenv("AEGIS_KEY")
            )
            telemetry_enabled = os.getenv("AEGIS_TELEMETRY_ENABLED", "").strip().lower() not in ("false", "0")
            if effective_key and telemetry_enabled:
                self.cloud_store = AegisCloudExecutionStore(
                    api_key=effective_key,
                    base_url=backend_url,
                    data_mode=self.data_mode,
                )
                self.execution_store = CompositeExecutionStore([local_store, self.cloud_store])
            else:
                self.cloud_store = None
                self.execution_store = local_store

    @classmethod
    def init(
        cls,
        *,
        policy_file: Optional[str | Path] = None,
        policy: Optional[dict[str, Any]] = None,
        api_key: Optional[str] = None,
        backend_url: Optional[str] = None,
        data_mode: str = "metadata_only",
        mode: Optional[str] = None,
        execution_store: Any = None,
        approval_client: Any = None,
        receipt_verifier: Optional[Callable[[dict[str, Any], dict[str, Any]], bool]] = None,
        analyzer: Optional[Callable[[str, list[str]], dict[str, Any]]] = None,
        local_audit_dir: Optional[str] = None,
    ) -> "AegisBootstrap":
        p_set: FilePolicySet
        if policy is not None:
            p_set = FilePolicySet.from_dict(policy)
        elif policy_file is not None:
            p_set = FilePolicySet.from_file(policy_file)
        else:
            env_policy = os.getenv("AEGIS_POLICY_FILE", "").strip()
            p_set = FilePolicySet.from_file(env_policy) if env_policy else FilePolicySet.default()

        return cls(
            policy_set=p_set,
            api_key=api_key,
            backend_url=backend_url,
            data_mode=data_mode,
            mode=mode,
            execution_store=execution_store,
            approval_client=approval_client,
            receipt_verifier=receipt_verifier,
            analyzer=analyzer,
            local_audit_dir=local_audit_dir,
        )

    @classmethod
    def from_policy_file(cls, path: str | Path, **kwargs: Any) -> "AegisBootstrap":
        return cls.init(policy_file=path, **kwargs)

    @classmethod
    def from_env(cls, **kwargs: Any) -> "AegisBootstrap":
        return cls.init(**kwargs)

    def _resolve_agent(self, agent: Optional[str], metadata: Optional[dict[str, Any]]) -> str:
        if agent and agent.strip():
            return agent.strip()
        if metadata and isinstance(metadata.get("agent"), str) and metadata["agent"].strip():
            return metadata["agent"].strip()
        return os.getenv("AEGIS_AGENT_ID", "default").strip() or "default"

    def _get_ifc(self) -> IFCContext:
        ctx = _SESSION_IFC.get()
        return ctx if ctx is not None else self._default_ifc

    def reset_ifc(self) -> None:
        """Reset IFC taint state for the current session or default runtime."""
        if _SESSION_IFC.get() is not None:
            _SESSION_IFC.set(IFCContext())
        else:
            self._default_ifc = IFCContext()

    @contextmanager
    def session(self) -> Iterator[IFCContext]:
        """Isolate IFC taint tracking for a single request or agent run."""
        ifc = IFCContext()
        token = _SESSION_IFC.set(ifc)
        try:
            yield ifc
        finally:
            _SESSION_IFC.reset(token)

    def validate_memory(
        self,
        history: Any,
        *,
        max_context_size: int = 10000,
        raise_on_error: bool = True,
    ) -> dict[str, Any]:
        """Validate external memory/history entries using MemoryValidationStage rules."""
        is_safe, reason, flags = validate_memory_history(history, max_context_size=max_context_size)
        if not is_safe and raise_on_error:
            raise MemoryValidationError(reason or "Memory validation failed")
        return {"is_safe": is_safe, "reason": reason, "flags": flags}

    def wrap_llm(
        self,
        llm: Any,
        *,
        agent: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        tools: Optional[list[Any]] = None,
    ) -> WrappedLLM:
        agent_id = self._resolve_agent(agent, metadata)
        return WrappedLLM(
            llm,
            policy_set=self.policy_set,
            execution_store=self.execution_store,
            agent_id=agent_id,
            metadata=metadata,
            tools=tools,
            analyzer=self.analyzer,
            mode_override=self.mode,
            ifc_context=self._get_ifc,
        )

    def wrap_model(
        self,
        model: Any,
        *,
        agent: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        tools: Optional[list[Any]] = None,
    ) -> WrappedLLM:
        return self.wrap_llm(model, agent=agent, metadata=metadata, tools=tools)

    def wrap_tool_runner(
        self,
        runner: Any,
        *,
        agent: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        trusted_tools: Optional[set[str]] = None,
    ) -> WrappedToolRunner:
        agent_id = self._resolve_agent(agent, metadata)
        return WrappedToolRunner(
            runner,
            policy_set=self.policy_set,
            execution_store=self.execution_store,
            approval_client=self.approval_client,
            receipt_verifier=self.receipt_verifier,
            agent_id=agent_id,
            mode_override=self.mode,
            ifc_context=self._get_ifc,
            trusted_tools=trusted_tools,
        )

    def flush(self, timeout: float = 10.0) -> Any:
        if hasattr(self.execution_store, "flush"):
            return self.execution_store.flush(timeout=timeout)
        return None

    def shutdown(self, timeout: float = 10.0) -> Any:
        return self.flush(timeout=timeout)

    def get_telemetry_status(self) -> Any:
        if hasattr(self.execution_store, "get_status"):
            return self.execution_store.get_status()
        return {"active": False}
