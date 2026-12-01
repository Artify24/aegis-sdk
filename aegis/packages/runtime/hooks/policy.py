import logging
from typing import Any
from ...context import ExecutionContext
from ..kernel.state import State
from .base import RuntimeHook
from ...policy.base import PolicyProvider, PolicyViolationError, ApprovalRequiredError

logger = logging.getLogger(__name__)


class PolicyHook(RuntimeHook):
    """
    Hook that delegates evaluation to registered PolicyProviders.
    Enforces guardrails on inputs, outputs, and tools in enforce mode, or logs
    violations without blocking execution in monitor mode.
    """
    def __init__(self, policies: list[PolicyProvider], mode: str = "enforce"):
        self.policies = policies
        self.mode = str(mode or "enforce").strip().lower()

    def _is_monitor(self, obj: Any = None) -> bool:
        m = self.mode
        if obj is not None:
            if isinstance(obj, dict):
                m = str(obj.get("aegis_mode", m) or m).strip().lower()
            elif hasattr(obj, "aegis_mode"):
                m = str(getattr(obj, "aegis_mode") or m).strip().lower()
            elif hasattr(obj, "metadata") and isinstance(obj.metadata, dict):
                m = str(obj.metadata.get("aegis_mode", m) or m).strip().lower()
        return m in ("monitor", "monitoring")

    @staticmethod
    def _record_monitor_alert(state: Any, layer: str, exc: Exception) -> None:
        alert = {"layer": layer, "type": type(exc).__name__, "reason": str(exc)}
        if isinstance(state, dict):
            state.setdefault("monitoring_alerts", []).append(alert)
            l1 = state.get("layer1_context")
            if isinstance(l1, dict):
                l1.setdefault("monitoring_alerts", []).append(alert)
        else:
            alerts = getattr(state, "monitoring_alerts", None)
            if isinstance(alerts, list):
                alerts.append(alert)
            l1 = getattr(state, "layer1_context", None)
            if isinstance(l1, dict):
                l1.setdefault("monitoring_alerts", []).append(alert)

    @staticmethod
    def _evaluate_method_or_callable(policy: Any, method_name: str, payload: Any):
        if hasattr(policy, method_name):
            return getattr(policy, method_name)(payload)
        return None

    async def before_execution(self, context: ExecutionContext) -> None:
        pass

    async def before_llm(self, state: State) -> None:
        is_mon = self._is_monitor(state)
        for policy in self.policies:
            if hasattr(policy, "evaluate_input"):
                try:
                    await policy.evaluate_input(state)
                except (PolicyViolationError, ApprovalRequiredError) as exc:
                    if not is_mon:
                        raise
                    logger.warning("Monitor mode (%s before_llm): %s", type(policy).__name__, exc)
                    self._record_monitor_alert(state, "layer2_input", exc)

    async def after_llm(self, state: State, response: Any) -> None:
        is_mon = self._is_monitor(state)
        for policy in self.policies:
            if hasattr(policy, "evaluate_output"):
                try:
                    await policy.evaluate_output(response)
                except (PolicyViolationError, ApprovalRequiredError) as exc:
                    if not is_mon:
                        raise
                    logger.warning("Monitor mode (%s after_llm): %s", type(policy).__name__, exc)
                    self._record_monitor_alert(state, "layer2_output", exc)

    async def before_tool(self, tool_call: dict[str, Any]) -> None:
        is_mon = self._is_monitor(tool_call)
        for policy in self.policies:
            if hasattr(policy, "evaluate_tool"):
                try:
                    await policy.evaluate_tool(tool_call)
                except (PolicyViolationError, ApprovalRequiredError) as exc:
                    if not is_mon:
                        raise
                    logger.warning("Monitor mode (%s before_tool): %s", type(policy).__name__, exc)
                    self._record_monitor_alert(tool_call, "layer2_tool", exc)

    async def after_tool(self, tool_result: Any) -> None:
        pass

    async def after_execution(self, context: ExecutionContext, result: Any) -> None:
        pass
