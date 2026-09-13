from typing import Sequence, Optional
from ..config import AegisConfig
from .kernel.kernel import RuntimeKernel
from .hooks.policy import PolicyHook
from ..policy.base import PolicyProvider
from ..policy.compliance import ResponseComplianceValidator
from ..aegis import LLMProvider, ToolProvider, MemoryProvider
from .managers.budget import BudgetLimits, BudgetManager
from typing import Any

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
        adapter_name: Optional[str] = None,
        framework_runtime: Optional[Any] = None,
        budget_limits: Optional[BudgetLimits] = None,
    ) -> RuntimeKernel:
        # 1. Build the AegisConfig from the provided builder inputs
        model_id = getattr(provider, "model_id", "llama3-8b-8192")

        config = AegisConfig(
            model=model_id,
            tools=list(tools),
            system_prompt=system_prompt,
            provider=provider,
        )

        # 1b. Session budget enforcement (no-op unless limits configured;
        #     0 is a valid strict limit — only None disables a dimension)
        if budget_limits is not None and (
            budget_limits.max_tool_calls is not None
            or budget_limits.max_total_tokens is not None
            or budget_limits.max_executions is not None
        ):
            budget_manager: Optional[BudgetManager] = BudgetManager(budget_limits)
        else:
            budget_manager = None

        # 2. Instantiate Adapter if requested
        adapter = None
        if adapter_name == "langgraph" and framework_runtime:
            from ..adapters.langgraph.adapter import LangGraphAdapter
            adapter = LangGraphAdapter(framework_runtime)
        elif adapter_name == "crewai" and framework_runtime:
            from ..adapters.crewai.adapter import CrewAIAdapter
            adapter = CrewAIAdapter(framework_runtime)

        # 3. Instantiate the Runtime Kernel
        kernel = RuntimeKernel(
            config=config,
            memory=memory,
            execution_store=execution_store,
            adapter=adapter,
            budget_manager=budget_manager,
        )

        # 4. Register Policies as Hooks. The ResponseComplianceValidator is
        # default-on: every LLM output is checked against policy (content +
        # injection heads) even when the developer registers no policies.
        policy_list = list(policies) if policies else []
        policy_list.insert(0, ResponseComplianceValidator())
        policy_hook = PolicyHook(policies=policy_list)
        kernel.hook_manager.register(policy_hook)

        return kernel
