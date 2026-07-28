from typing import Protocol, Any
from packages.context import ExecutionContext
from packages.observability.models import ExecutionReport
from packages.models import ExecutionResult

class FrameworkAdapter(Protocol):
    """
    Protocol for plugging an external agent framework into the Aegis Runtime.
    Adapters handle Layer 3 (Execution) while keeping Layer 1, 2, and 4 intact.
    """
    async def execute(
        self, 
        context: ExecutionContext, 
        inputs: dict[str, Any], 
        report: ExecutionReport
    ) -> ExecutionResult:
        """
        Execute the external framework.
        
        The adapter is responsible for:
        1. Invoking the framework's runtime.
        2. Intercepting telemetry (tool calls, tokens, latency, steps).
        3. Populating the `ExecutionReport` with the captured telemetry.
        4. Returning a standardized `ExecutionResult`.
        """
        ...
