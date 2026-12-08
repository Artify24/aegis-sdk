import time
import logging
from typing import Dict, List, Any
from ..events.bus import RuntimeEventBus
from ..events.models import RuntimeEvent, ToolStarted, ToolFinished, KillSwitchActivated, SecurityAlertEvent

logger = logging.getLogger(__name__)

class BehaviorMonitor:
    """
    Observes live execution to track API calls, Tool Calls, Memory I/O, etc.
    Provides real-time anomaly detection and execution telemetry.
    """
    def __init__(self, event_bus: RuntimeEventBus):
        self.event_bus = event_bus
        self.execution_graph: List[Dict[str, Any]] = []
        self._recent_tool_invocations: List[tuple[str, float]] = []
        self._is_killed = False
        
        if hasattr(self.event_bus, "subscribe_all"):
            self.event_bus.subscribe_all(self._observe_event)
        
    async def _observe_event(self, event: RuntimeEvent) -> None:
        """Record the event into the execution graph and check for security anomalies."""
        node = {
            "event_type": type(event).__name__,
            "timestamp": event.timestamp,
            "step_id": event.step_id,
            "details": event.__dict__.copy()
        }
        self.execution_graph.append(node)
        
        if isinstance(event, KillSwitchActivated):
            self._is_killed = True
            logger.critical(f"[BehaviorMonitor] Recorded KillSwitch activation: {event.reason}")

        elif isinstance(event, ToolStarted):
            now = time.time()
            self._recent_tool_invocations.append((event.tool_name, now))
            # Keep only invocations from last 5 seconds
            self._recent_tool_invocations = [
                (t, ts) for t, ts in self._recent_tool_invocations if (now - ts) <= 5.0
            ]

            # Anomaly 1: Tool invocation attempted after KillSwitch activated
            if self._is_killed:
                logger.critical(f"[BehaviorMonitor] ANOMALY: Tool '{event.tool_name}' invoked after KillSwitch was activated!")
                await self.event_bus.publish(SecurityAlertEvent(
                    alert_type="POST_KILL_INVOCATION_ATTEMPT",
                    severity="CRITICAL",
                    details={"tool_name": event.tool_name}
                ))

            # Anomaly 2: Rapid tool enumeration (>4 distinct tools in <5 seconds)
            distinct_tools = set(t for t, _ in self._recent_tool_invocations)
            if len(distinct_tools) >= 4:
                logger.warning(f"[BehaviorMonitor] ANOMALY: Rapid tool enumeration detected ({len(distinct_tools)} tools in 5s)!")
                await self.event_bus.publish(SecurityAlertEvent(
                    alert_type="RAPID_TOOL_ENUMERATION",
                    severity="HIGH",
                    details={"tools": list(distinct_tools)}
                ))

            logger.info(f"[BehaviorMonitor] Observed Tool Start: {event.tool_name}")

        elif isinstance(event, ToolFinished):
            logger.info(f"[BehaviorMonitor] Observed Tool Finish: {event.tool_name} (Success: {event.success})")
            
    def get_graph(self) -> List[Dict[str, Any]]:
        """Returns the full execution graph for this session."""
        return self.execution_graph

