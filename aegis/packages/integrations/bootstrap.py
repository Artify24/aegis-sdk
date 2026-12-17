"""A1 — One-Bootstrap Easy-Integrate Runtime (`Aegis.init(...)`)."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Set

from ..governance.ifc import IFCContext
from ..layers.layer1.exceptions import MemoryValidationError
from ..runtime.managers.budget import BudgetLimits, BudgetManager
from ..observability.store import AegisCloudExecutionStore, CompositeExecutionStore, JsonExecutionStore
from ..policy.file_policy import FilePolicySet
from ..policy.cache import PolicyCache, PolicySnapshot
from ..hitl.binding import verify_receipt_ed25519, load_approval_public_keys
from ..hitl.client import ApprovalClient
from ..observability.store import DEFAULT_BACKEND_URL
from .llm_wrapper import WrappedLLM, validate_memory_history
from .tool_wrapper import WrappedToolRunner

logger = logging.getLogger("aegis.integrations.bootstrap")


@dataclass
class SessionGuard:
    """Per-session security context guarding all 4 Aegis pillars + budget + kill switch + parked calls."""
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    ifc: IFCContext = field(default_factory=IFCContext)
    allowed_tools_by_agent: dict[str, Optional[Set[str]]] = field(default_factory=dict)
    budget: BudgetManager = field(default_factory=lambda: BudgetManager(BudgetLimits()))
    killed: bool = False
    kill_reason: Optional[str] = None
    policy_snapshot: Optional[FilePolicySet] = None
    parked_calls: dict[str, dict[str, Any]] = field(default_factory=dict)


_SESSION_GUARD: ContextVar[Optional[SessionGuard]] = ContextVar("aegis_session_guard", default=None)


class AegisBootstrap:
    """Single-bootstrap Aegis runtime for wrapping LLMs, agents, and tool runners.

    HITL mode is permanently locked to "dashboard" — all high-risk actions require
    out-of-band human approval via the Aegis dashboard.
    """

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
        budget_limits: Optional[BudgetLimits] = None,
        sanitize_tool_outputs: bool = True,
    ) -> None:
        # HITL mode is permanently locked to "dashboard"
        hitl_mode_env = os.getenv("AEGIS_HITL_MODE", "dashboard").strip().lower()
        if hitl_mode_env != "dashboard":
            raise ValueError("HITL mode is permanently locked to 'dashboard' and cannot be changed.")

        self.policy_set = policy_set or FilePolicySet.default()
        self.data_mode = (data_mode or os.getenv("AEGIS_DATA_MODE") or "metadata_only").strip().lower()
        self.mode = mode.strip().lower() if isinstance(mode, str) and mode.strip() else None
        self.analyzer = analyzer
        self._sanitize_tool_outputs = sanitize_tool_outputs

        # Resolve effective API key (used for execution store and approval client creation)
        effective_key = (
            api_key
            or os.getenv("AEGIS_PROJECT_KEY")
            or os.getenv("AEGIS_API_KEY")
            or os.getenv("AEGIS_BACKEND_KEY")
            or os.getenv("AEGIS_KEY")
        )

        # Create or use provided approval client
        if approval_client is not None:
            self.approval_client = approval_client
            self._owns_approval_client = False
        else:
            # API key is required when creating a new approval client
            if not effective_key:
                raise ValueError("Aegis.init() requires an API key because dashboard HITL is permanently enabled.")
            self.approval_client = ApprovalClient(
                api_key=effective_key,
                base_url=backend_url or DEFAULT_BACKEND_URL,
            )
            self._owns_approval_client = True

        # Perform initial synchronous bootstrap fetch
        bootstrap_data = self._initial_bootstrap_sync()

        # Wire receipt verifier: default to Ed25519 if bootstrap provided keys
        if receipt_verifier is not None:
            self.receipt_verifier = receipt_verifier
        else:
            boot_keys = bootstrap_data.get("approval_public_keys") or {}
            if boot_keys:
                loaded_keys = load_approval_public_keys(boot_keys)
                if loaded_keys:
                    self.receipt_verifier = lambda receipt, ticket: verify_receipt_ed25519(receipt, loaded_keys)
                else:
                    self.receipt_verifier = self._verify_receipt_fallback
            else:
                self.receipt_verifier = self._verify_receipt_fallback

        # Initialize execution store
        if execution_store is not None:
            self.execution_store = execution_store
            self.cloud_store = execution_store if isinstance(execution_store, AegisCloudExecutionStore) else None
        else:
            local_store = JsonExecutionStore(directory=local_audit_dir)
            telemetry_enabled = os.getenv("AEGIS_TELEMETRY_ENABLED", "").strip().lower() not in ("false", "0")
            if effective_key and telemetry_enabled:
                self.cloud_store = AegisCloudExecutionStore(
                    api_key=effective_key,
                    base_url=backend_url or DEFAULT_BACKEND_URL,
                    data_mode=self.data_mode,
                )
                self.execution_store = CompositeExecutionStore([local_store, self.cloud_store])
            else:
                self.cloud_store = None
                self.execution_store = local_store

        # Initialize PolicyCache with base policy set and approval client
        self._policy_cache = PolicyCache(
            base_policy_set=self.policy_set,
            approval_client=self.approval_client,
            poll_interval_seconds=20.0,
        )
        # Apply initial bootstrap data
        if bootstrap_data:
            self._policy_cache.apply_bootstrap_data(bootstrap_data)

        # Start background sync thread
        self._policy_cache.start_background_sync()

        # Default session guard (used outside of explicit session())
        # Use pinned policy snapshot from cache
        self._default_guard = SessionGuard(
            budget=BudgetManager(budget_limits or BudgetLimits()),
            policy_snapshot=self._policy_cache.current().policy_set,
        )
        self._global_killed = False
        self._global_kill_reason: Optional[str] = None

    def _initial_bootstrap_sync(self) -> dict[str, Any]:
        """Perform initial synchronous bootstrap fetch.
        
        Returns bootstrap data dict, or empty dict on failure (policy cache keeps last known good).
        """
        try:
            if hasattr(self.approval_client, "fetch_bootstrap_sync"):
                return self.approval_client.fetch_bootstrap_sync() or {}
            import asyncio
            # Run fetch_bootstrap in a new event loop if needed
            try:
                asyncio.get_running_loop()
                # If we're already in an async context, we can't use run_until_complete
                # Create a new thread to run the async call
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(asyncio.run, self.approval_client.fetch_bootstrap())
                    return future.result(timeout=15.0) or {}
            except RuntimeError:
                # No running loop, safe to use asyncio.run
                return asyncio.run(self.approval_client.fetch_bootstrap()) or {}
        except Exception as exc:
            logger.debug("Initial bootstrap fetch failed: %s", exc)
            return {}

    def _verify_receipt_fallback(self, receipt: dict[str, Any], ticket: dict[str, Any]) -> bool:
        """Fallback receipt verification when Ed25519 keys are not available.
        
        Checks tool_name, args_hash, and decision field.
        """
        return (
            receipt.get("tool_name") == ticket.get("tool_name")
            and receipt.get("args_hash") == ticket.get("args_hash")
            and str(receipt.get("decision") or "").upper() in ("ALLOW", "APPROVE", "APPROVED")
        )

    @classmethod
    def init(
        cls,
        *,
        policy_file: Optional[str | Path] = None,
        policy: Optional[dict[str, Any]] = None,
        api_key: Optional[str] = None,
        backend_url: Optional[str] = None,
        data_mode: str = "metadata_only",
        mode: str = "enforce",
        execution_store: Any = None,
        approval_client: Any = None,
        receipt_verifier: Optional[Callable[[dict[str, Any], dict[str, Any]], bool]] = None,
        analyzer: Optional[Callable[[str, list[str]], dict[str, Any]]] = None,
        local_audit_dir: Optional[str] = None,
        budget_limits: Optional[BudgetLimits] = None,
        max_tool_calls: Optional[int] = None,
        max_total_tokens: Optional[int] = None,
        max_executions: Optional[int] = None,
        sanitize_tool_outputs: bool = True,
    ) -> "AegisBootstrap":
        # HITL mode is permanently locked to "dashboard"
        hitl_mode_env = os.getenv("AEGIS_HITL_MODE", "dashboard").strip().lower()
        if hitl_mode_env != "dashboard":
            raise ValueError("HITL mode is permanently locked to 'dashboard' and cannot be changed.")

        p_set: FilePolicySet
        if policy is not None:
            p_set = FilePolicySet.from_dict(policy)
        elif policy_file is not None:
            p_set = FilePolicySet.from_file(policy_file)
        else:
            env_policy = os.getenv("AEGIS_POLICY_FILE", "").strip()
            p_set = FilePolicySet.from_file(env_policy) if env_policy else FilePolicySet.default()

        # Build BudgetLimits from either budget_limits or individual params
        if budget_limits is None and any(v is not None for v in (max_tool_calls, max_total_tokens, max_executions)):
            budget_limits = BudgetLimits(
                max_tool_calls=max_tool_calls,
                max_total_tokens=max_total_tokens,
                max_executions=max_executions,
            )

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
            budget_limits=budget_limits,
            sanitize_tool_outputs=sanitize_tool_outputs,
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

    def _get_session(self) -> SessionGuard:
        ctx = _SESSION_GUARD.get()
        if ctx is None:
            self._refresh_default_guard()
        return ctx if ctx is not None else self._default_guard

    def _get_ifc(self) -> IFCContext:
        """Backwards-compatible accessor returning the IFCContext from the active SessionGuard."""
        return self._get_session().ifc

    def reset_ifc(self) -> None:
        """Reset IFC taint state for the current session or default runtime."""
        session = self._get_session()
        session.ifc = IFCContext()

    @contextmanager
    def session(self) -> Iterator[SessionGuard]:
        """
        Isolate a full SessionGuard (IFC + budget + kill switch + parked calls + policy snapshot)
        for a single request or agent run. The policy snapshot is pinned at session start from
        the live PolicyCache so in-flight runs do not drift mid-turn.
        """
        # Get current pinned policy snapshot from cache
        snap = self._policy_cache.current()
        guard = SessionGuard(
            budget=BudgetManager(self._default_guard.budget.limits),
            policy_snapshot=snap.policy_set,
        )
        token = _SESSION_GUARD.set(guard)
        try:
            yield guard
        finally:
            _SESSION_GUARD.reset(token)

    def _refresh_default_guard(self) -> None:
        """Refresh the default guard's policy snapshot from the cache.
        
        Called when no explicit session is active to keep the default guard's
        policy snapshot up to date with live policy changes.
        """
        ctx = _SESSION_GUARD.get()
        if ctx is None:
            snap = self._policy_cache.current()
            self._default_guard.policy_snapshot = snap.policy_set

    # --- Backwards-compatible IFC-only session context manager ---
    @contextmanager
    def ifc_session(self) -> Iterator[IFCContext]:
        """Legacy: isolate only IFC taint tracking (deprecated, use .session() instead)."""
        with self.session() as guard:
            yield guard.ifc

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
            session_getter=self._get_session,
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
            session_getter=self._get_session,
            sanitize_outputs=self._sanitize_tool_outputs,
        )

    # --- SessionGuard / Runtime Governance API ---

    def kill(self, reason: str = "Manual kill switch activated", *, session_only: bool = False) -> None:
        """
        Activate the kill switch.
        
        Args:
            reason: Human-readable reason for the kill.
            session_only: If True, kill only the active SessionGuard (or default).
                        If False, set global kill flag affecting all future sessions.
        """
        if session_only:
            session = self._get_session()
            session.killed = True
            session.kill_reason = reason
        else:
            self._global_killed = True
            self._global_kill_reason = reason
            # Also kill the default guard
            self._default_guard.killed = True
            self._default_guard.kill_reason = reason

    def is_killed(self, *, session_only: bool = False) -> bool:
        """Check if kill switch is active."""
        if session_only:
            return self._get_session().killed
        return self._global_killed or self._default_guard.killed

    def kill_reason(self, *, session_only: bool = False) -> Optional[str]:
        """Get the kill reason if active."""
        if session_only:
            return self._get_session().kill_reason
        return self._global_kill_reason or self._default_guard.kill_reason

    def wrap_tools(
        self,
        tools: list[Any],
        *,
        agent: Optional[str] = None,
        trusted_tools: Optional[set[str]] = None,
    ) -> list[Any]:
        """
        Wrap each individual tool (supporting LangChain BaseTool/StructuredTool and plain Python callables)
        while strictly preserving .name, .description, .args_schema, and sync/async signatures
        so LangGraph ToolNode and bind_tools() never see schema drift.
        
        Each wrapped tool routes through WrappedToolRunner._authorize logic.
        """
        from langchain_core.tools import BaseTool
        import inspect

        agent_id = self._resolve_agent(agent, None)
        tool_map: dict[str, Any] = {}
        for tool in tools:
            if isinstance(tool, BaseTool):
                tool_map[tool.name] = tool
            elif callable(tool):
                tool_map[getattr(tool, "__name__", "unknown_tool")] = tool

        class _ToolDispatchRunner:
            def run(self, tool_name: str, args: Any = None, **kw: Any) -> Any:
                target = tool_map.get(tool_name)
                if target is None:
                    raise KeyError(f"Unknown wrapped tool '{tool_name}'")
                if isinstance(target, BaseTool):
                    return target.invoke(args if args is not None else {})
                if isinstance(args, dict):
                    return target(**args, **kw)
                return target(args, **kw) if args is not None else target(**kw)

            async def arun(self, tool_name: str, args: Any = None, **kw: Any) -> Any:
                target = tool_map.get(tool_name)
                if target is None:
                    raise KeyError(f"Unknown wrapped tool '{tool_name}'")
                if isinstance(target, BaseTool):
                    return await target.ainvoke(args if args is not None else {})
                if inspect.iscoroutinefunction(target):
                    if isinstance(args, dict):
                        return await target(**args, **kw)
                    return await (target(args, **kw) if args is not None else target(**kw))
                res = target(**args, **kw) if isinstance(args, dict) else (target(args, **kw) if args is not None else target(**kw))
                return await res if inspect.isawaitable(res) else res

        runner = self.wrap_tool_runner(
            _ToolDispatchRunner(),
            agent=agent_id,
            trusted_tools=trusted_tools,
        )
        
        wrapped = []
        for tool in tools:
            if isinstance(tool, BaseTool):
                # LangChain tool: wrap while preserving all schema attributes
                wrapped_tool = self._wrap_langchain_tool(tool, runner, agent_id)
                wrapped.append(wrapped_tool)
            elif callable(tool):
                # Plain callable: create a wrapper function
                wrapped_fn = self._wrap_callable_tool(tool, runner, agent_id)
                wrapped.append(wrapped_fn)
            else:
                # Assume it's already a dict or OpenAI tool schema - pass through
                wrapped.append(tool)
        return wrapped

    def _dispatch_tool(self, tool_name: str, args: Any, **kwargs: Any) -> Any:
        """Internal dispatcher - in practice this would route to the actual tool implementation."""
        # This is a placeholder; the real dispatch happens via the runner's __call__
        raise NotImplementedError("Tool dispatch should be handled by the wrapped runner")

    def _wrap_langchain_tool(self, tool: Any, runner: WrappedToolRunner, agent_id: str) -> Any:
        """Wrap a LangChain BaseTool preserving all schema attributes."""
        from langchain_core.tools import BaseTool
        import functools
        from typing import Optional, Type
        from pydantic import BaseModel
        
        original_name = tool.name
        original_description = tool.description
        original_args_schema = tool.args_schema
        
        # Create a new tool class that wraps the original
        # Define annotations in the class namespace for Pydantic compatibility
        namespace = {
            "name": original_name,
            "description": original_description,
            "args_schema": original_args_schema,
            "__annotations__": {
                "name": str,
                "description": str,
                "args_schema": Optional[Type[BaseModel]],
            },
            "__module__": tool.__class__.__module__,
        }
        
        # Add _run and _arun methods
        def _run_impl(self, *args: Any, **kwargs: Any) -> Any:
            if len(args) == 1 and not kwargs and isinstance(args[0], dict):
                tool_args = args[0]
            elif len(args) == 1 and not kwargs:
                tool_args = {"input": args[0]}
            else:
                tool_args = kwargs if kwargs else (args[0] if args else {})
            return runner.run(original_name, tool_args)
        
        async def _arun_impl(self, *args: Any, **kwargs: Any) -> Any:
            if len(args) == 1 and not kwargs and isinstance(args[0], dict):
                tool_args = args[0]
            elif len(args) == 1 and not kwargs:
                tool_args = {"input": args[0]}
            else:
                tool_args = kwargs if kwargs else (args[0] if args else {})
            return await runner.arun(original_name, tool_args)
        
        namespace["_run"] = _run_impl
        namespace["_arun"] = _arun_impl
        
        WrappedTool = type(
            f"Wrapped{original_name.capitalize()}Tool",
            (BaseTool,),
            namespace
        )
        
        wrapped = WrappedTool()
        return wrapped

    def _wrap_callable_tool(self, func: Callable, runner: WrappedToolRunner, agent_id: str) -> Callable:
        """Wrap a plain callable preserving signature and metadata."""
        import functools
        import inspect
        
        tool_name = getattr(func, "__name__", "unknown_tool")
        tool_description = getattr(func, "__doc__", "") or ""
        
        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            # Convert to args dict for the runner
            sig = inspect.signature(func)
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            tool_args = dict(bound.arguments)
            return runner.run(tool_name, tool_args)
        
        @functools.wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            sig = inspect.signature(func)
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            tool_args = dict(bound.arguments)
            return await runner.arun(tool_name, tool_args)
        
        # Return appropriate wrapper based on whether func is async
        if inspect.iscoroutinefunction(func):
            wrapper = async_wrapper
        else:
            wrapper = sync_wrapper
        
        # Preserve metadata
        wrapper.__name__ = tool_name
        wrapper.__doc__ = tool_description
        wrapper.__annotations__ = getattr(func, "__annotations__", {})
        wrapper._aegis_tool_name = tool_name
        wrapper._aegis_wrapped = True
        
        return wrapper

    def parked_requests(self) -> list[dict[str, Any]]:
        """
        Return a list of all parked tool calls across active sessions.
        Each entry contains: execution_id, tool_name, args_hash, ticket, etc.
        """
        results = []
        session = self._get_session()
        for exec_id, parked in session.parked_calls.items():
            results.append({
                "execution_id": exec_id,
                "tool_name": parked.get("tool_name"),
                "args": parked.get("args"),
                "args_hash": parked.get("args_hash"),
                "ticket": parked.get("ticket"),
                "agent": parked.get("agent"),
            })
        return results

    def cancel_parked(self, execution_id: str, reason: str = "Cancelled by caller") -> bool:
        """
        Cancel a parked tool call by execution_id.
        
        Args:
            execution_id: The execution ID of the parked call.
            reason: Cancellation reason.
            
        Returns:
            True if the parked call was found and cancelled, False otherwise.
        """
        session = self._get_session()
        if execution_id in session.parked_calls:
            parked = session.parked_calls.pop(execution_id)
            # If there's a ticket with approval_id, try to cancel upstream
            ticket = parked.get("ticket")
            if ticket and self.approval_client and hasattr(self.approval_client, "cancel_approval"):
                approval_id = ticket.get("approval_id")
                if approval_id:
                    try:
                        import asyncio
                        asyncio.create_task(self.approval_client.cancel_approval(approval_id, reason=reason))
                    except Exception:
                        logger.debug("Failed to cancel upstream approval for %s", execution_id)
            return True
        return False

    def resume_parked(self, execution_id: str, receipt: dict[str, Any]) -> Any:
        """
        Resume a parked tool call by verifying the receipt and executing the stored callable.
        
        Args:
            execution_id: The execution ID of the parked call.
            receipt: The signed approval receipt from the dashboard.
            
        Returns:
            The result of the tool execution.
            
        Raises:
            KeyError: If execution_id not found in parked calls.
            ValueError: If receipt verification fails.
            PolicyViolationError: If the tool is now denied by the latest policy.
            SecurityBlockError: If the tool is now security-blocked by the latest policy.
        """
        from ..policy.base import PolicyViolationError, SecurityBlockError
        
        session = self._get_session()
        if execution_id not in session.parked_calls:
            raise KeyError(f"Parked call not found: {execution_id}")
        
        parked = session.parked_calls[execution_id]
        ticket = parked.get("ticket")
        
        if not ticket:
            raise ValueError(f"No ticket found for parked execution {execution_id}")
        
        # Verify receipt using the configured receipt verifier
        tool_name = parked.get("tool_name")
        args = parked.get("args")
        args_hash = parked.get("args_hash")
        
        if not self.receipt_verifier(receipt, {"tool_name": tool_name, "args_hash": args_hash}):
            raise ValueError("Receipt verification failed: tool_name or args_hash mismatch")
        
        # Check latest policy snapshot before executing
        # Get the agent_id from the parked call (or fallback to default)
        agent_id = parked.get("agent") or "default"
        latest_snapshot = self._policy_cache.current()
        latest_policy_set = latest_snapshot.policy_set
        
        if latest_policy_set is not None:
            # Check if tool is now denied by the latest policy
            if latest_policy_set.is_denied(agent_id, tool_name):
                # Remove from parked calls before raising
                session.parked_calls.pop(execution_id, None)
                raise PolicyViolationError(
                    f"Tool '{tool_name}' was denied by an updated policy while parked. "
                    f"Execution aborted."
                )
            
            # Check if tool is now security-blocked (more severe)
            # Note: is_denied checks both deny_tools and allow_tools, but for security blocks
            # we might want to check the policy evaluation more deeply
            # For now, is_denied covers the main case
        
        # Execute the stored callable
        callable_fn = parked.get("callable")
        if not callable_fn:
            raise ValueError(f"No callable stored for parked execution {execution_id}")
        
        # Remove from parked calls before executing (prevents double-execution)
        session.parked_calls.pop(execution_id, None)
        
        return callable_fn()

    def flush(self, timeout: float = 10.0) -> Any:
        if hasattr(self.execution_store, "flush"):
            return self.execution_store.flush(timeout=timeout)
        return None

    def shutdown(self, timeout: float = 10.0) -> Any:
        # Stop PolicyCache background sync
        try:
            self._policy_cache.stop_background_sync()
        except Exception:
            logger.debug("PolicyCache background sync shutdown error", exc_info=True)

        # Close approval client if we own it
        if getattr(self, "_owns_approval_client", False) and self.approval_client is not None:
            try:
                import asyncio
                asyncio.run(self.approval_client.aclose())
            except Exception:
                logger.debug("Approval client close error", exc_info=True)

        return self.flush(timeout=timeout)

    def get_telemetry_status(self) -> Any:
        if hasattr(self.execution_store, "get_status"):
            return self.execution_store.get_status()
        return {"active": False}
