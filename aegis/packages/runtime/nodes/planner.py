from ..kernel.state import State
from langchain_core.language_models.chat_models import BaseChatModel
from ..events.bus import RuntimeEventBus
from ..events.models import PlannerStepStarted, PlannerStepFinished
from ..hooks.base import HookManager

from ...policy.base import PolicyViolationError, ApprovalRequiredError, SessionKilledException
from langchain_core.messages import AIMessage
import asyncio
import logging

logger = logging.getLogger(__name__)


class PlannerNode:
    """
    The Planner node wraps the developer's chosen LLM invocation.

    Binding-level least privilege: when Layer 1 context is present, ONLY the
    tools listed in ``allowed_tools`` are bound for this invocation — the LLM
    literally cannot see or propose anything else. When ``allowed_tools == []``
    or no tools match, any pre-existing tool binding is stripped cleanly so
    the LLM runs purely text-only.
    """

    def __init__(
        self,
        llm: BaseChatModel,
        event_bus: RuntimeEventBus = None,
        hook_manager: HookManager = None,
        fallback_llm: BaseChatModel = None,
        timeout_seconds: int = 30,
        system_prompt: str = None,
        all_tools: list = None,
    ):
        self.llm = llm
        self.event_bus = event_bus
        self.hook_manager = hook_manager
        self.fallback_llm = fallback_llm
        self.timeout_seconds = timeout_seconds
        self.system_prompt = system_prompt
        self.all_tools = list(all_tools) if all_tools else []
        self._binding_cache: dict = {}
        self._fallback_binding_cache: dict = {}

    @staticmethod
    def _tool_name(t) -> str:
        return getattr(t, "name", getattr(t, "__name__", ""))

    @staticmethod
    def _unwrap_unbound(llm):
        """Strip any outer LangChain bind_tools RunnableBinding wrapper."""
        current = llm
        for _ in range(8):
            if current is None:
                break
            bound = getattr(current, "bound", None)
            kwargs = getattr(current, "kwargs", None)
            if bound is not None and isinstance(kwargs, dict) and "tools" in kwargs:
                current = bound
                continue
            break
        return current

    def _binding_for(self, base_llm, cache: dict, selected_names):
        """Return a runnable bound to strictly `selected_names` tools (or unbound if empty)."""
        clean_base = self._unwrap_unbound(base_llm)
        if not self.all_tools:
            return clean_base
        key = frozenset(n for n in selected_names if n)
        if key in cache:
            return cache[key]
        name_set = set(key)
        selected = [t for t in self.all_tools if self._tool_name(t) in name_set]
        if selected and hasattr(clean_base, "bind_tools"):
            try:
                bound = clean_base.bind_tools(selected)
            except Exception:
                logger.warning("Per-request tool binding failed; using unbound model.", exc_info=True)
                bound = clean_base
        else:
            # Zero tools qualified -> guarantee clean unbound model (never leak tools).
            bound = clean_base
        cache[key] = bound
        return bound

    def _resolve_models(self, state: State):
        """Pick (primary, fallback) runnables per this request's allowlist."""
        layer1_ctx = {}
        try:
            layer1_ctx = state.get("layer1_context", {}) if isinstance(state, dict) else getattr(state, "layer1_context", {}) or {}
        except Exception:
            layer1_ctx = {}

        if not self.all_tools:
            return self._unwrap_unbound(self.llm), self._unwrap_unbound(self.fallback_llm)

        allowed = layer1_ctx.get("allowed_tools")
        if allowed is None:
            # Default strictly fail-closed: bind no tools if Layer-1 context omitted allowed_tools.
            names = []
        else:
            names = [str(a) for a in allowed]
        primary = self._binding_for(self.llm, self._binding_cache, names)
        fallback = None
        if self.fallback_llm is not None:
            fallback = self._binding_for(self.fallback_llm, self._fallback_binding_cache, names)
        return primary, fallback

    async def __call__(self, state: State):
        try:
            session_killed = (
                state.get("session_killed", False)
                if isinstance(state, dict)
                else getattr(state, "session_killed", False)
            )
            layer1_ctx = (
                state.get("layer1_context", {})
                if isinstance(state, dict)
                else getattr(state, "layer1_context", {}) or {}
            )
            if session_killed or layer1_ctx.get("session_killed"):
                raise SessionKilledException("Execution halted: session killed prior to planner invocation.")

            if self.hook_manager:
                await self.hook_manager.before_llm(state)

            if self.event_bus:
                await self.event_bus.publish(PlannerStepStarted())

            messages_to_send = state.messages
            active_system_prompt = self.system_prompt or ""
            runtime_guidance = layer1_ctx.get("runtime_guidance")
            if runtime_guidance:
                guidance_block = (
                    f"\n\n[AEGIS RUNTIME SECURITY GUIDANCE]\n"
                    f"Policy Mandate: {runtime_guidance}\n"
                    f"You MUST strictly comply with this security directive when generating your plan or calling tools."
                )
                active_system_prompt = (active_system_prompt + guidance_block).strip()

            if active_system_prompt:
                from langchain_core.messages import SystemMessage
                messages_to_send = [SystemMessage(content=active_system_prompt)] + list(messages_to_send)

            primary_llm, fallback_model = self._resolve_models(state)

            response = None
            try:
                response = await asyncio.wait_for(
                    primary_llm.ainvoke(messages_to_send),
                    timeout=self.timeout_seconds
                )
            except Exception as e:
                logger.debug(f"Primary model execution failed: {e}.")
                if fallback_model:
                    logger.debug("Attempting invocation with fallback LLM.")
                    try:
                        response = await asyncio.wait_for(
                            fallback_model.ainvoke(messages_to_send),
                            timeout=self.timeout_seconds
                        )
                    except Exception as fb_err:
                        raise RuntimeError(f"Primary ({e}) and fallback ({fb_err}) execution failed.")
                else:
                    raise RuntimeError(f"Primary model execution failed: {e}")

            if self.hook_manager:
                await self.hook_manager.after_llm(state, response)

            if self.event_bus:
                await self.event_bus.publish(PlannerStepFinished(decision="Decided next step", reasoning="Based on tools"))

            return {"messages": [response]}
        except (ApprovalRequiredError, PolicyViolationError, SessionKilledException):
            raise
