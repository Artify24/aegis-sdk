from typing import Sequence, Optional
from packages.config import AegisConfig
from packages.runtime.kernel.kernel import RuntimeKernel
from packages.runtime.hooks.policy import PolicyHook
from packages.policy.base import PolicyProvider
from packages.aegis import LLMProvider, ToolProvider, MemoryProvider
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
    ) -> RuntimeKernel:
        # 1. Build the AegisConfig from the provided builder inputs
        model_id = getattr(provider, "model_id", "llama3-8b-8192")
        
        config = AegisConfig(
            model=model_id,
            tools=list(tools),
            system_prompt=system_prompt
        )
        
        # 2. Instantiate Adapter if requested
        adapter = None
        if adapter_name == "langgraph" and framework_runtime:
            from packages.adapters.langgraph.adapter import LangGraphAdapter
            adapter = LangGraphAdapter(framework_runtime)
        elif adapter_name == "crewai" and framework_runtime:
            from packages.adapters.crewai.adapter import CrewAIAdapter
            adapter = CrewAIAdapter(framework_runtime)

        # 3. Instantiate the Runtime Kernel
        kernel = RuntimeKernel(
            config=config, 
            memory=memory, 
            execution_store=execution_store,
            adapter=adapter
        )
        
        # 4. Register Policies as Hooks
        if policies:
            policy_hook = PolicyHook(policies=list(policies))
            kernel.hook_manager.register(policy_hook)
            
        return kernel
