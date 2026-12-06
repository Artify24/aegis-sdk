from typing import Sequence, Optional, Any
from ..config import AegisConfig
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
    ) -> RuntimeKernel:
        model_id = getattr(provider, "model_id", "llama3-8b-8192")
        raw_mode = str(mode or "enforce").strip().lower()
        normalized_mode = "monitor" if raw_mode in ("monitor", "monitoring") else "enforce"

        config = AegisConfig(
            model=model_id,
            tools=list(tools),
            system_prompt=system_prompt,
            provider=provider,
            mode=normalized_mode,
        )

        if budget_limits is not None and (
            budget_limits.max_tool_calls is not None
            or budget_limits.max_total_tokens is not None
            or budget_limits.max_executions is not None
        ):
            budget_manager: Optional[BudgetManager] = BudgetManager(budget_limits)
        else:
            budget_manager = None

        kernel = RuntimeKernel(
            config=config,
            memory=memory,
            execution_store=execution_store,
            budget_manager=budget_manager,
            brain=brain,
        )

        adapted_policies: list[Any] = []
        for p in (policies or []):
            if hasattr(p, "evaluate_input") or hasattr(p, "evaluate_output") or hasattr(p, "evaluate_tool"):
                adapted_policies.append(p)
            elif hasattr(p, "evaluate"):
                adapted_policies.append(_LegacyPolicyAdapter(p))
            else:
                adapted_policies.append(p)

        policy_list = [ResponseComplianceValidator()] + adapted_policies
        policy_hook = PolicyHook(policies=policy_list, mode=normalized_mode)
        kernel.hook_manager.register(policy_hook)

        return kernel
