from typing import Sequence, Optional, Any
from ..config import AegisConfig, normalize_aegis_mode
from .kernel.kernel import RuntimeKernel
from .hooks.policy import PolicyHook
from ..policy.base import PolicyProvider, PolicyViolationError
from ..policy.compliance import ResponseComplianceValidator
from ..aegis import LLMProvider, ToolProvider, MemoryProvider
from .managers.budget import BudgetLimits, BudgetManager


class _LegacyPolicyAdapter:
    """Adapts a simple `.evaluate(action, context) -> bool` object into PolicyProvider."""
    def __init__(self, inner: Any):
        self.inner = inner

    async def evaluate_input(self, state: Any) -> None:
        pass

    async def evaluate_output(self, response: Any) -> None:
        pass

    async def evaluate_tool(self, tool_call: dict[str, Any]) -> None:
        res = self.inner.evaluate(str(tool_call.get("name", "")), tool_call)
        if hasattr(res, "__await__"):
            res = await res
        if res is False:
            raise PolicyViolationError(
                f"Custom policy '{type(self.inner).__name__}' rejected tool '{tool_call.get('name', '')}'."
            )


class RuntimeFactory:
    """
    Translates the public builder API into internal runtime objects.
    """
    @staticmethod
    def build(
        provider: LLMProvider,
        tools: Sequence[ToolProvider],
        policies: Sequence[PolicyProvider],
        memory: Optional[MemoryProvider] = None,
        system_prompt: Optional[str] = None,
        execution_store: Optional[Any] = None,
        budget_limits: Optional[BudgetLimits] = None,
        mode: str = "enforce",
        brain: Optional[Any] = None,
        hitl_mode: str = "chat",
        hitl_timeout_seconds: float = 3600.0,
        hitl_poll_interval_seconds: float = 1.0,
        approval_client: Optional[Any] = None,
        approval_public_keys: Optional[dict[str, str]] = None,
        event_bus: Optional[Any] = None,
        temperature: float = 0.5,
        max_tokens: Optional[int] = 1024,
        timeout_seconds: int = 45,
        fallback_model: Optional[Any] = None,
        parking_enabled: Optional[bool] = None,
        security_override_enabled: Optional[bool] = None,
        security_override_require_admin: Optional[bool] = None,
        parked_ledger: Optional[Any] = None,
        pending_hitl_store: Optional[Any] = None,
        session_transcript: Optional[Any] = None,
        state_backend: Optional[str] = None,
        state_url: Optional[str] = None,
        state_encryption_key: Optional[str] = None,
        state_lease_ttl_seconds: Optional[int] = None,
        state_session_ttl_seconds: Optional[int] = None,
        state_redis_client: Optional[Any] = None,
        state_mongo_db: Optional[Any] = None,
        environment: Optional[str] = None,
        workspace_id: Optional[str] = None,
        project_id: Optional[str] = None,
        agent_id: Optional[str] = None,
    ) -> RuntimeKernel:
        model_id = getattr(provider, "model_id", "llama3-8b-8192")
        normalized_mode = normalize_aegis_mode(mode)

        extra_cfg: dict[str, Any] = {}
        if parking_enabled is not None:
            extra_cfg["parking_enabled"] = bool(parking_enabled)
        if security_override_enabled is not None:
            extra_cfg["security_override_enabled"] = bool(security_override_enabled)
        if security_override_require_admin is not None:
            extra_cfg["security_override_require_admin"] = bool(security_override_require_admin)
        if state_backend is not None:
            extra_cfg["state_backend"] = str(state_backend)
        if state_url is not None:
            extra_cfg["state_url"] = str(state_url)
        if state_encryption_key is not None:
            extra_cfg["state_encryption_key"] = state_encryption_key
        if state_lease_ttl_seconds is not None:
            extra_cfg["state_lease_ttl_seconds"] = int(state_lease_ttl_seconds)
        if state_session_ttl_seconds is not None:
            extra_cfg["state_session_ttl_seconds"] = int(state_session_ttl_seconds)
        if state_redis_client is not None:
            extra_cfg["state_redis_client"] = state_redis_client
        if state_mongo_db is not None:
            extra_cfg["state_mongo_db_client"] = state_mongo_db
        if environment is not None:
            extra_cfg["environment"] = str(environment)
        if workspace_id is not None:
            extra_cfg["workspace_id"] = str(workspace_id)
        if project_id is not None:
            extra_cfg["project_id"] = str(project_id)
        if agent_id is not None:
            extra_cfg["agent_id"] = str(agent_id)

        config = AegisConfig(
            model=model_id,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            fallback_model=fallback_model,
            tools=list(tools),
            system_prompt=system_prompt,
            provider=provider,
            mode=normalized_mode,
            hitl_mode=hitl_mode,
            hitl_timeout_seconds=hitl_timeout_seconds,
            hitl_poll_interval_seconds=hitl_poll_interval_seconds,
            approval_client=approval_client,
            approval_public_keys=approval_public_keys,
            **extra_cfg,
        )

        has_budget_limits = budget_limits is not None and (
            budget_limits.max_tool_calls is not None
            or budget_limits.max_total_tokens is not None
            or budget_limits.max_executions is not None
        )

        eff_memory = memory
        eff_parked_ledger = parked_ledger
        eff_pending_hitl = pending_hitl_store
        eff_effect_ledger: Optional[Any] = None
        eff_transcript = session_transcript
        eff_redis_client = config.state_redis_client
        budget_manager: Optional[Any] = None

        norm_backend = str(getattr(config, "state_backend", "memory") or "memory").strip().lower()
        norm_env = str(getattr(config, "environment", "development") or "development").strip().lower()
        if norm_backend not in ("memory", "local", "inmemory") or norm_env in ("prod", "production"):
            from .distributed import build_distributed_state_bundle

            bundle = build_distributed_state_bundle(
                backend=norm_backend,
                url=config.state_url,
                redis_client=config.state_redis_client,
                mongo_db=config.state_mongo_db_client,
                mongo_db_name=config.state_mongo_db,
                encryption_key=config.state_encryption_key,
                budget_limits=budget_limits if has_budget_limits else None,
                lease_ttl_seconds=config.state_lease_ttl_seconds,
                session_ttl_seconds=config.state_session_ttl_seconds,
                checkpoint_max_bytes=config.state_checkpoint_max_bytes,
                workspace_id=config.workspace_id,
                project_id=config.project_id,
                agent_id=config.agent_id,
                environment=norm_env,
            )
            if eff_memory is None and bundle.checkpointer is not None:
                eff_memory = bundle.checkpointer
            if eff_parked_ledger is None and bundle.parked_ledger is not None:
                eff_parked_ledger = bundle.parked_ledger
            if eff_pending_hitl is None and bundle.pending_hitl_store is not None:
                eff_pending_hitl = bundle.pending_hitl_store
            if eff_transcript is None and bundle.session_transcript is not None:
                eff_transcript = bundle.session_transcript
            if bundle.effect_ledger is not None:
                eff_effect_ledger = bundle.effect_ledger
            if bundle.budget_manager is not None:
                budget_manager = bundle.budget_manager
            if eff_redis_client is None and bundle.redis_client is not None:
                eff_redis_client = bundle.redis_client
            if (
                bundle.telemetry_outbox is not None
                and execution_store is not None
                and getattr(execution_store, "_outbox_store", None) is None
                and hasattr(execution_store, "_outbox_store")
            ):
                execution_store._outbox_store = bundle.telemetry_outbox

        if budget_manager is None and has_budget_limits:
            budget_manager = BudgetManager(budget_limits)

        kernel = RuntimeKernel(
            config=config,
            memory=eff_memory,
            execution_store=execution_store,
            budget_manager=budget_manager,
            brain=brain,
            event_bus=event_bus,
            parked_ledger=eff_parked_ledger,
            pending_hitl_store=eff_pending_hitl,
            effect_ledger=eff_effect_ledger,
            session_transcript=eff_transcript,
            distributed_redis_client=eff_redis_client,
        )

        adapted_policies: list[Any] = []
        for p in (policies or []):
            if hasattr(p, "evaluate_input") or hasattr(p, "evaluate_output") or hasattr(p, "evaluate_tool"):
                adapted_policies.append(p)
            elif hasattr(p, "evaluate"):
                adapted_policies.append(_LegacyPolicyAdapter(p))
            else:
                adapted_policies.append(p)

        policy_rule_texts: list[str] = []
        for p in adapted_policies:
            rules_attr = getattr(p, "rules", None)
            if isinstance(rules_attr, list):
                policy_rule_texts.extend(str(r) for r in rules_attr)

        policy_list = [ResponseComplianceValidator(brain=brain)] + adapted_policies
        policy_hook = PolicyHook(policies=policy_list, mode=normalized_mode)
        kernel.hook_manager.register(policy_hook)
        kernel._policy_rules = policy_rule_texts

        return kernel
