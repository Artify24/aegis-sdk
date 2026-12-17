import logging
from typing import Any
from ...config import normalize_aegis_mode
from ...context import ExecutionContext
from ..kernel.state import State
from .base import RuntimeHook
from ...models import ApprovalKind, BlockKind
from ...policy.base import (
    ApprovalRequiredError,
    PolicyProvider,
    PolicyViolationError,
    SecurityBlockError,
)

logger = logging.getLogger(__name__)


class PolicyHook(RuntimeHook):
    """
    Hook that delegates evaluation to registered PolicyProviders.
    Enforces guardrails on inputs, outputs, and tools in enforce mode, or logs
    violations without blocking execution in monitor mode.
    """
    def __init__(self, policies: list[PolicyProvider], mode: str = "enforce"):
        self.policies = policies
        self.mode = normalize_aegis_mode(mode)

    def _is_monitor(self, obj: Any = None) -> bool:
        m = self.mode
        if obj is not None:
            if isinstance(obj, dict):
                m = normalize_aegis_mode(obj.get("aegis_mode", m))
            elif hasattr(obj, "aegis_mode"):
                m = normalize_aegis_mode(getattr(obj, "aegis_mode") or m)
            elif hasattr(obj, "metadata") and isinstance(obj.metadata, dict):
                m = normalize_aegis_mode(obj.metadata.get("aegis_mode", m))
        return m == "monitor"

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

    def _resolve_policies(self, state: State) -> list[PolicyProvider]:
        """Resolve the pinned policy snapshot for this run from state/metadata.
        
        Checks state["layer1_context"].get("policy_snapshot_policies") or state.metadata
        first and falls back to self.policies.
        """
        # Check layer1_context first
        l1 = state.get("layer1_context") if isinstance(state, dict) else getattr(state, "layer1_context", None)
        if isinstance(l1, dict):
            snapshot_policies = l1.get("policy_snapshot_policies")
            if snapshot_policies:
                return snapshot_policies
        
        # Check metadata
        metadata = state.get("metadata") if isinstance(state, dict) else getattr(state, "metadata", None)
        if isinstance(metadata, dict):
            snapshot_policies = metadata.get("policy_snapshot_policies")
            if snapshot_policies:
                return snapshot_policies
        
        # Fallback to registered policies
        return self.policies

    async def before_execution(self, context: ExecutionContext) -> None:
        pass

    @staticmethod
    def _resolve_hitl_mode(state: Any, l1: Any) -> str:
        l1_mode = l1.get("hitl_mode") if isinstance(l1, dict) else None
        st_mode = state.get("hitl_mode") if isinstance(state, dict) else getattr(state, "hitl_mode", None)
        return str(l1_mode or st_mode or "chat").strip().lower()

    async def before_llm(self, state: State) -> None:
        is_mon = self._is_monitor(state)
        policies = self._resolve_policies(state)
        for policy in policies:
            if hasattr(policy, "evaluate_input"):
                try:
                    await policy.evaluate_input(state)
                except SecurityBlockError as exc:
                    if not is_mon:
                        raise
                    logger.warning("Monitor mode (%s before_llm): %s", type(policy).__name__, exc)
                    self._record_monitor_alert(state, "layer2_input", exc)
                except ApprovalRequiredError as exc:
                    if is_mon:
                        logger.warning("Monitor mode (%s before_llm): %s", type(policy).__name__, exc)
                        self._record_monitor_alert(state, "layer2_input", exc)
                        continue
                    l1 = state.get("layer1_context") if isinstance(state, dict) else getattr(state, "layer1_context", None)
                    hitl_mode = self._resolve_hitl_mode(state, l1)
                    if hitl_mode == "dashboard" and isinstance(l1, dict):
                        l1.setdefault("deferred_policy_blocks", []).append({
                            "reason": str(exc),
                            "policy_id": getattr(exc, "policy_id", None),
                            "approval_kind": ApprovalKind.TOOL_APPROVAL.value,
                            "block_kind": BlockKind.APPROVAL.value,
                            "read_only_exempt": bool(getattr(exc, "read_only_exempt", False)),
                        })
                        continue
                    raise
                except PolicyViolationError as exc:
                    if is_mon:
                        logger.warning("Monitor mode (%s before_llm): %s", type(policy).__name__, exc)
                        self._record_monitor_alert(state, "layer2_input", exc)
                        continue
                    l1 = state.get("layer1_context") if isinstance(state, dict) else getattr(state, "layer1_context", None)
                    hitl_mode = self._resolve_hitl_mode(state, l1)
                    if (
                        hitl_mode == "dashboard"
                        and isinstance(l1, dict)
                        and getattr(exc, "overridable", False)
                        and getattr(exc, "approval_kind", None) is not None
                    ):
                        l1.setdefault("deferred_policy_blocks", []).append({
                            "reason": str(exc),
                            "policy_id": getattr(exc, "policy_id", None),
                            "approval_kind": getattr(exc, "approval_kind").value,
                            "block_kind": getattr(exc, "block_kind").value,
                            "read_only_exempt": bool(getattr(exc, "read_only_exempt", False)),
                        })
                        continue
                    raise

    async def after_llm(self, state: State, response: Any) -> None:
        is_mon = self._is_monitor(state)
        grant = state.get("active_approval_grant") if isinstance(state, dict) else getattr(state, "active_approval_grant", None)
        has_verified_grant = (
            grant is not None
            and hasattr(grant, "approval_id")
            and hasattr(grant, "receipt_signature")
        )
        grant_kind = (
            str(getattr(grant, "approval_kind", "") or "").upper()
            if has_verified_grant
            else ""
        )
        policies = self._resolve_policies(state)
        for policy in policies:
            if hasattr(policy, "evaluate_output"):
                try:
                    await policy.evaluate_output(response)
                except SecurityBlockError as exc:
                    if (
                        has_verified_grant
                        and grant_kind == "SECURITY_OVERRIDE"
                        and bool(getattr(grant, "override_acknowledged", False))
                    ):
                        continue
                    if not is_mon:
                        raise
                    logger.warning("Monitor mode (%s after_llm): %s", type(policy).__name__, exc)
                    self._record_monitor_alert(state, "layer2_output", exc)
                except (PolicyViolationError, ApprovalRequiredError) as exc:
                    if has_verified_grant and grant_kind in {"POLICY_OVERRIDE", "SECURITY_OVERRIDE"}:
                        continue
                    if not is_mon:
                        raise
                    logger.warning("Monitor mode (%s after_llm): %s", type(policy).__name__, exc)
                    self._record_monitor_alert(state, "layer2_output", exc)

    async def before_tool(self, tool_call: dict[str, Any]) -> None:
        from ...policy.base import SecurityBlockError

        is_mon = self._is_monitor(tool_call)
        grant = tool_call.get("approval_grant")
        has_verified_grant = (
            grant is not None
            and hasattr(grant, "approval_id")
            and hasattr(grant, "receipt_signature")
        )
        grant_kind = (
            str(getattr(grant, "approval_kind", "TOOL_APPROVAL") or "TOOL_APPROVAL").upper()
            if has_verified_grant
            else ""
        )
        policies = self._resolve_policies(tool_call)
        for policy in policies:
            if hasattr(policy, "evaluate_tool"):
                try:
                    await policy.evaluate_tool(tool_call)
                except ApprovalRequiredError as exc:
                    if has_verified_grant:
                        logger.info(
                            "ApprovalRequiredError satisfied by signed grant %s",
                            getattr(grant, "approval_id", ""),
                        )
                        continue
                    if not is_mon:
                        raise
                    logger.warning("Monitor mode (%s before_tool): %s", type(policy).__name__, exc)
                    self._record_monitor_alert(tool_call, "layer2_tool", exc)
                except SecurityBlockError as exc:
                    if (
                        has_verified_grant
                        and grant_kind == "SECURITY_OVERRIDE"
                        and bool(getattr(grant, "override_acknowledged", False))
                    ):
                        logger.warning(
                            "SecurityBlockError overridden by admin signed SECURITY_OVERRIDE grant %s",
                            getattr(grant, "approval_id", ""),
                        )
                        continue
                    raise
                except PolicyViolationError as exc:
                    if (
                        has_verified_grant
                        and grant_kind in {"POLICY_OVERRIDE", "SECURITY_OVERRIDE"}
                        and (bool(getattr(exc, "overridable", True)) or grant_kind == "SECURITY_OVERRIDE")
                    ):
                        logger.warning(
                            "PolicyViolationError overridden by signed %s grant %s",
                            grant_kind,
                            getattr(grant, "approval_id", ""),
                        )
                        continue
                    if not is_mon:
                        raise
                    logger.warning("Monitor mode (%s before_tool): %s", type(policy).__name__, exc)
                    self._record_monitor_alert(tool_call, "layer2_tool", exc)

    async def after_tool(self, tool_result: Any) -> None:
        pass

    async def after_execution(self, context: ExecutionContext, result: Any) -> None:
        pass
