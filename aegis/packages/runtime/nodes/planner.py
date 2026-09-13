from ..kernel.state import State
from langchain_core.language_models.chat_models import BaseChatModel
from ..events.bus import RuntimeEventBus
from ..events.models import PlannerStepStarted, PlannerStepFinished
from ..hooks.base import HookManager

from ...policy.base import PolicyViolationError, ApprovalRequiredError
from langchain_core.messages import AIMessage
import asyncio
import logging

logger = logging.getLogger(__name__)

class PlannerNode:
    """
    The Planner node wraps the developer's chosen LLM invocation.
    It takes the current State, calls the LLM (which has tools bound to it),
    and returns the LLM's response to be appended to the state.

    Binding-level least privilege: when Layer 1 context is present, ONLY the
    tools listed in ``allowed_tools`` are bound for this invocation — the LLM
    literally cannot see or propose anything else. Bindings are cached per
    tool-set so repeated selections cost nothing.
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
        # frozenset(tool names) -> bound runnable (primary)
        self._binding_cache: dict = {}
        self._fallback_binding_cache: dict = {}

    @staticmethod
    def _tool_name(t) -> str:
        return getattr(t, "name", getattr(t, "__name__", ""))

    def _binding_for(self, base_llm, cache: dict, selected_names):
        """Return a runnable bound to exactly `selected_names` tools (cached)."""
        if not self.all_tools:
            return base_llm
        key = frozenset(n for n in selected_names if n)
        if key in cache:
            return cache[key]
        name_set = set(key)
        selected = [t for t in self.all_tools if self._tool_name(t) in name_set]
        if selected and hasattr(base_llm, "bind_tools"):
            try:
                bound = base_llm.bind_tools(selected)
            except Exception:
                logger.warning("Per-request tool binding failed; using unbound model.", exc_info=True)
                bound = base_llm
        else:
            # No tools qualified -> bind none: pure conversational model.
            bound = base_llm
        cache[key] = bound
        return bound

    def _resolve_models(self, state: State):
        """Pick (primary, fallback) runnables per this request's allowlist."""
        layer1_ctx = {}
        try:
            layer1_ctx = state.get("layer1_context", {}) if isinstance(state, dict) else getattr(state, "layer1_context", {}) or {}
        except Exception:
            layer1_ctx = {}

        allowed = layer1_ctx.get("allowed_tools")
        if allowed is None or not self.all_tools:
            # No Layer-1 selection info -> default full binding (legacy path).
            return self.llm, self.fallback_llm

        names = [str(a) for a in allowed]
        primary = self._binding_for(self.llm, self._binding_cache, names)
        fallback = None
        if self.fallback_llm is not None:
            fallback = self._binding_for(self.fallback_llm, self._fallback_binding_cache, names)
        return primary, fallback

    async def __call__(self, state: State):
        try:
            if self.hook_manager:
                await self.hook_manager.before_llm(state)

            if self.event_bus:
                await self.event_bus.publish(PlannerStepStarted())

            # Prepend system prompt if provided
            messages_to_send = state.messages
            if self.system_prompt:
                from langchain_core.messages import SystemMessage
                messages_to_send = [SystemMessage(content=self.system_prompt)] + messages_to_send

            primary_llm, fallback_model = self._resolve_models(state)

            # Call the LLM with timeout and optional fallback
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
        except (ApprovalRequiredError, PolicyViolationError):
            raise
