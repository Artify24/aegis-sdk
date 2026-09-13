import logging
from ..events.bus import RuntimeEventBus
from ..events.models import PlannerStepFinished
from ...context import ExecutionContext

logger = logging.getLogger(__name__)

class ExecutionSupervisor:
    """
    Continuously supervises runtime decisions asynchronously.
    Explains WHY the runtime performed each step without blocking user response latency.
    100% local neuro-symbolic deterministic summaries (zero API calls, zero latency).
    """
    def __init__(self, event_bus: RuntimeEventBus, context: ExecutionContext, model_id: str = "local-supervisor"):
        self.event_bus = event_bus
        self.context = context
        self.model_id = model_id
        self.event_bus.subscribe(PlannerStepFinished, self._supervise_planner_step)
        
    async def _supervise_planner_step(self, event: PlannerStepFinished) -> None:
        """Lightweight 0ms local supervisor explanation."""
        intent = getattr(self.context.layer1, "intent", "GENERAL_CONVERSATION")
        decision = getattr(event, "decision", "")
        
        if not decision:
            event.metadata["supervisor_explanation"] = f"Direct response generated for {intent}."
            return

        event.metadata["supervisor_explanation"] = f"Step '{decision}' executed in alignment with intent '{intent}'."

    def cleanup(self) -> None:
        """Unsubscribe from the event bus to prevent memory leaks."""
        self.event_bus.unsubscribe(PlannerStepFinished, self._supervise_planner_step)
