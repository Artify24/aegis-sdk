from ..kernel.state import State
from langchain_core.language_models.chat_models import BaseChatModel
from ..events.bus import RuntimeEventBus
from ..events.models import PlannerStepStarted, PlannerStepFinished
from ..hooks.base import HookManager

from ...config import env_flag
from ...policy.base import PolicyViolationError, ApprovalRequiredError, SessionKilledException
from langchain_core.messages import SystemMessage
import asyncio
import inspect
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

_TOOL_SCHEMA_ERROR_MARKERS = (
    "tool_use_failed",
    "failed_generation",
    "tool call validation",
    "invalid tool call",
    "tool_use_error",
    "did not match schema",
    "arguments must be valid json",
)

_NON_RETRYABLE_MARKERS = (
    "context_length_exceeded",
    "maximum context length",
    "context length",
    "rate limit",
    "rate_limit",
    "authentication",
    "unauthorized",
    "invalid api key",
    "permission denied",
)


def _error_text(exc: BaseException) -> str:
    parts = [str(exc)]
    body = getattr(exc, "body", None)
    if body is not None:
        parts.append(str(body))
    if exc.__cause__ is not None:
        parts.append(str(exc.__cause__))
    return " ".join(parts).lower()


def _is_tool_schema_failure(exc: BaseException) -> bool:
    """Return True only when *exc* is a retryable LLM tool-call syntax/schema error."""
    name = type(exc).__name__.lower()
    text = _error_text(exc)
    if any(marker in text for marker in _NON_RETRYABLE_MARKERS):
        return False
    if name in {"toolusefailederror", "toolcallvalidationerror"}:
        return True
    return any(marker in text for marker in _TOOL_SCHEMA_ERROR_MARKERS)


def _tool_schema_dict(tool: Any) -> dict[str, Any]:
    args_schema = getattr(tool, "args_schema", None)
    if args_schema is not None and hasattr(args_schema, "model_json_schema"):
        try:
            return args_schema.model_json_schema()
        except Exception:
            pass
    if callable(tool):
        try:
            sig = inspect.signature(tool)
            props = {
                pname: {"type": "string"}
                for pname in sig.parameters
                if pname not in ("self", "cls")
            }
            return {"type": "object", "properties": props, "additionalProperties": True}
        except Exception:
            pass
    return {"type": "object", "additionalProperties": True}


def _build_schema_repair_message(exc: BaseException, bound_tools: list[Any]) -> SystemMessage:
    schemas = [
        {
            "name": getattr(tool, "name", getattr(tool, "__name__", "")),
            "description": (getattr(tool, "description", getattr(tool, "__doc__", "")) or "")[:300],
            "arguments_schema": _tool_schema_dict(tool),
        }
        for tool in bound_tools
    ]
    return SystemMessage(content=(
        "AEGIS TOOL-CALL REPAIR\n"
        "Your previous response was rejected because the tool call did not match "
        "the bound tool schema. Retry once.\n"
        "Rules:\n"
        "- Call only the tools listed below.\n"
        "- Arguments must be valid JSON matching the schema exactly.\n"
        "- Do not add markdown, prose, XML tags, or unknown keys.\n"
        f"Provider error: {type(exc).__name__}: {str(exc)[:500]}\n"
        f"Allowed tools and schemas: {json.dumps(schemas, ensure_ascii=False)[:6000]}"
    ))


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

    def _resolve_models_sync(self, state: State):
        """Internal resolver returning (bound_tools, primary, fallback)."""
        layer1_ctx = {}
        try:
            layer1_ctx = state.get("layer1_context", {}) if isinstance(state, dict) else getattr(state, "layer1_context", {}) or {}
        except Exception:
            layer1_ctx = {}

        if not self.all_tools:
            return [], self._unwrap_unbound(self.llm), self._unwrap_unbound(self.fallback_llm)

        allowed = layer1_ctx.get("allowed_tools")
        caller_allowed = layer1_ctx.get("caller_allowed_tools")
        if allowed is None:
            # Default strictly fail-closed: bind no tools if Layer-1 context omitted allowed_tools.
            names = []
        elif caller_allowed is not None:
            caller_set = {str(a) for a in caller_allowed}
            names = [str(a) for a in allowed if str(a) in caller_set]
        else:
            names = [str(a) for a in allowed]
        name_set = {n for n in names if n}
        bound_tools = [t for t in self.all_tools if self._tool_name(t) in name_set]
        primary = self._binding_for(self.llm, self._binding_cache, names)
        fallback = None
        if self.fallback_llm is not None:
            fallback = self._binding_for(self.fallback_llm, self._fallback_binding_cache, names)
        return bound_tools, primary, fallback

    def _resolve_models(self, state: State):
        """Pick (primary, fallback) runnables per this request's allowlist."""
        _bound_tools, primary, fallback = self._resolve_models_sync(state)
        return primary, fallback

    async def _invoke_once(self, model: Any, messages: list[Any], timeout: int) -> Any:
        return await asyncio.wait_for(model.ainvoke(messages), timeout=timeout)

    async def _invoke_with_schema_retry(
        self,
        model: Any,
        messages: list[Any],
        timeout: int,
        bound_tools: list[Any],
        state: Any,
    ) -> tuple[Any, SystemMessage | None, int]:
        retries = int(
            state.get("planner_tool_schema_retries", 0)
            if isinstance(state, dict)
            else getattr(state, "planner_tool_schema_retries", 0)
        )
        try:
            response = await self._invoke_once(model, messages, timeout)
            invalid_calls = getattr(response, "invalid_tool_calls", None)
            if invalid_calls and retries == 0 and env_flag("AEGIS_PLANNER_SCHEMA_RETRY_ENABLED", True):
                raise ValueError(f"invalid tool call: {invalid_calls}")
            return response, None, retries
        except (
            asyncio.TimeoutError,
            asyncio.CancelledError,
            ApprovalRequiredError,
            PolicyViolationError,
            SessionKilledException,
        ):
            raise
        except Exception as exc:
            if (
                not env_flag("AEGIS_PLANNER_SCHEMA_RETRY_ENABLED", True)
                or not _is_tool_schema_failure(exc)
                or retries >= 1
            ):
                raise
            retries += 1
            if isinstance(state, dict):
                state["planner_tool_schema_retries"] = retries
            elif hasattr(state, "planner_tool_schema_retries"):
                try:
                    setattr(state, "planner_tool_schema_retries", retries)
                except Exception:
                    pass
            repair = _build_schema_repair_message(exc, bound_tools)
            logger.warning("Planner tool-schema failure; retrying once with schema feedback: %s", exc)
            try:
                response = await self._invoke_once(model, [*messages, repair], timeout)
                return response, repair, retries
            except Exception as retry_exc:
                setattr(retry_exc, "_aegis_repair_message", repair)
                setattr(retry_exc, "_aegis_retries", retries)
                raise

    async def propose(self, state: Any) -> tuple[Any, int, list[Any]]:
        """Generate one candidate planner response (used by __call__ & ResumeWorker prompt-override gates)."""
        layer1_ctx = (
            state.get("layer1_context", {})
            if isinstance(state, dict)
            else getattr(state, "layer1_context", {}) or {}
        )
        raw_messages = state.get("messages", []) if isinstance(state, dict) else getattr(state, "messages", [])
        messages_to_send = list(raw_messages)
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
            messages_to_send = [SystemMessage(content=active_system_prompt)] + messages_to_send

        bound_tools, primary_llm, fallback_model = self._resolve_models_sync(state)
        schema_retries = int(
            state.get("planner_tool_schema_retries", 0)
            if isinstance(state, dict)
            else getattr(state, "planner_tool_schema_retries", 0)
        )
        try:
            response, _repair_msg, schema_retries = await self._invoke_with_schema_retry(
                primary_llm, messages_to_send, self.timeout_seconds, bound_tools, state
            )
            return response, schema_retries, bound_tools
        except Exception as e:
            logger.debug(f"Primary model execution failed: {e}.")
            schema_retries = max(schema_retries, int(getattr(e, "_aegis_retries", 0) or 0))
            repair_msg = getattr(e, "_aegis_repair_message", None)
            if fallback_model:
                logger.debug("Attempting invocation with fallback LLM.")
                fb_messages = [*messages_to_send, repair_msg] if repair_msg is not None else messages_to_send
                try:
                    response = await self._invoke_once(fallback_model, fb_messages, self.timeout_seconds)
                    return response, schema_retries, bound_tools
                except Exception as fb_err:
                    raise RuntimeError(f"Primary ({e}) and fallback ({fb_err}) execution failed.")
            elif _is_tool_schema_failure(e) and schema_retries > 0:
                raise
            else:
                raise RuntimeError(f"Primary model execution failed: {e}")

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

            response, schema_retries, _bound = await self.propose(state)

            if self.hook_manager:
                await self.hook_manager.after_llm(state, response)

            if self.event_bus:
                await self.event_bus.publish(PlannerStepFinished(decision="Decided next step", reasoning="Based on tools"))

            updated_alerts = list(
                state.get("monitoring_alerts", []) if isinstance(state, dict) else (getattr(state, "monitoring_alerts", None) or [])
            )
            for al in (layer1_ctx.get("monitoring_alerts") or []):
                if al not in updated_alerts:
                    updated_alerts.append(al)

            return {
                "messages": [response],
                "monitoring_alerts": updated_alerts,
                "layer1_context": layer1_ctx,
                "planner_tool_schema_retries": schema_retries,
            }
        except (ApprovalRequiredError, PolicyViolationError, SessionKilledException):
            raise
