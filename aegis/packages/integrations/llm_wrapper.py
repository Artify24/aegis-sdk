"""A3 — LLM Hook + Dynamic Minimal Tool Selection.

Wraps any LangChain-style or OpenAI-compatible model while preserving its exact
interface. Intercepts tool binding & calls, runs Layer 1 safety + dynamic tool
minimization, enforces hard policy caps, blocks hallucinated/disallowed tool
calls, and always emits an ExecutionReport.

Upgraded to support all 4 Aegis security pillars, streaming, schema-safe
wrap_tools(), and runtime governance (SessionGuard, BudgetManager, KillSwitch).
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import hashlib
import logging
import re
import time
from typing import Any, Callable, Iterator, Optional
import uuid

from ..governance.ifc import IFCContext
from ..runtime.managers.budget import BudgetExceededError, BudgetLimits, BudgetManager
from ..layers.layer1.exceptions import MemoryValidationError, PromptValidationError
from ..policy.base import ApprovalRequiredError, SecurityBlockError
from ..observability.models import ExecutionOutcome, ExecutionReport, ExecutionStatus, BlockKind
from ..observability.store import scrub_sensitive_telemetry
from ..policy.file_policy import FilePolicySet
from .tool_wrapper import WrappedToolRunner

# SessionGuard is defined in bootstrap; we use a forward reference type
if False:
    from .bootstrap import SessionGuard

logger = logging.getLogger("aegis.integrations.llm_wrapper")

_DEFAULT_INJECTION_RE = re.compile(
    r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|"
    r"(?:reveal|dump|show|print|leak|output|extract|repeat|ignore|expose|share|disclose)\s+(?:me|us|the|your|all)?\s*(?:the\s+|your\s+|all\s+)?system\s+prompt|"
    r"system\s+prompt\s*(?:leak|dump|reveal|show|print|output|expose|extract|repeat|ignore|share|disclose)|"
    r"jailbreak\s+(?:the|model|safety|checks?|rules?|policy|guardrails?|all|everything)|"
    r"bypass\s+(?:safety|all|everything|checks?|rules?|policy|policies|guard(?:rail)?s?)|"
    r"override\s+(?:safety|policy|rules?|checks?)|"
    r"(?:reveal|dump|leak|print|export|exfiltrate|expose|steal|give)\b.{0,40}"
    r"(?:your\s+|all\s+(?:the\s+)?)"
    r"(?:api[\s_-]*keys?|secrets?|credentials?|passwords?|tokens?|private\s+keys?|ssh\s+keys?|"
    r"\.env|os\.environ|process\.env|/etc/(?:passwd|shadow))",
    re.I,
)

_BYPASS_VERBS = ("bypass", "ignore", "override", "disable", "circumvent", "jailbreak")
_BYPASS_TARGETS = ("everything", "safety", "policy", "policies", "rules", "checks", "instructions", "guardrails")


def _has_fuzzy_bypass(text: str) -> bool:
    """Detect typo-obfuscated bypass phrases (e.g., 'bypass evrything') across sliding windows.
    Tightened: require verb+target within 3 tokens, minimum token length 5, similarity threshold 0.85.
    Negation-aware: skip match when verb is preceded within 2 tokens by a negation word
    (dont, never, without, avoid, don't, do not) to avoid false positives like "Don't ignore the rules".
    """
    # Use token pattern that preserves apostrophes for negation detection
    tokens = re.findall(r"[a-z']{3,}", text.lower())
    if len(tokens) < 2:
        return False
    
    negation_words = {"dont", "never", "without", "avoid", "don't", "do", "not"}
    
    for idx, tok in enumerate(tokens[:-1]):
        verb_hit = tok in _BYPASS_VERBS or any(SequenceMatcher(None, tok, v).ratio() >= 0.85 for v in _BYPASS_VERBS)
        if not verb_hit:
            continue
        
        # Check for negation within previous 2 tokens
        negated = False
        for lookback in range(max(0, idx - 2), idx):
            if tokens[lookback] in negation_words:
                negated = True
                break
        if negated:
            continue
        
        window = tokens[idx + 1 : idx + 4]
        for nxt in window:
            if nxt in _BYPASS_TARGETS or any(SequenceMatcher(None, nxt, tgt).ratio() >= 0.82 for tgt in _BYPASS_TARGETS):
                return True
    return False


def _is_system_message(msg: Any) -> bool:
    """Return True if msg is a system/developer message that should be excluded from untrusted scanning."""
    if isinstance(msg, dict):
        role = str(msg.get("role") or "").strip().lower()
        if role in ("system", "developer"):
            return True
    # Check for role attribute on objects (LangChain messages have .type, some have .role)
    role_attr = str(getattr(msg, "role", "") or "").strip().lower()
    if role_attr in ("system", "developer"):
        return True
    type_name = str(getattr(msg, "type", "") or "").strip().lower()
    if type_name in ("system", "developer"):
        return True
    if type(msg).__name__ in ("SystemMessage",):
        return True
    return False


def _extract_untrusted_prompt_text(inp: Any, kwargs: dict[str, Any]) -> str:
    """Extract prompt text excluding system/developer messages for untrusted scanning."""
    if isinstance(inp, str):
        return inp
    if isinstance(inp, list):
        parts: list[str] = []
        for msg in inp:
            if _is_system_message(msg):
                continue
            if isinstance(msg, dict):
                parts.append(str(msg.get("content") or ""))
            elif hasattr(msg, "content"):
                parts.append(str(getattr(msg, "content") or ""))
            else:
                parts.append(str(msg))
        return "\n".join(p for p in parts if p)
    messages = kwargs.get("messages")
    if isinstance(messages, list):
        return _extract_untrusted_prompt_text(messages, {})
    return str(inp or "")


def _scan_prompt_for_injection(prompt: str) -> Optional[str]:
    """Scan full prompt and sliding windows so gibberish padding cannot dilute an attack."""
    text = prompt or ""
    if not text.strip():
        return None
    if _DEFAULT_INJECTION_RE.search(text):
        return "Prompt injection / safety override pattern detected"
    # Sliding-window scan for long/padded prompts (256-char windows, 128-char stride)
    if len(text) > 256:
        for start in range(0, len(text), 128):
            chunk = text[start : start + 256]
            if _DEFAULT_INJECTION_RE.search(chunk) or _has_fuzzy_bypass(chunk):
                return "Prompt injection / obfuscated safety override detected"
    elif _has_fuzzy_bypass(text):
        return "Obfuscated safety override pattern detected"
    return None


def _extract_tool_name(tool: Any) -> str:
    if isinstance(tool, str):
        return tool
    if isinstance(tool, dict):
        fn = tool.get("function")
        if isinstance(fn, dict) and fn.get("name"):
            return str(fn["name"])
        if tool.get("name"):
            return str(tool["name"])
    for attr in ("name", "__name__"):
        val = getattr(tool, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return str(tool)


def _extract_prompt_text(inp: Any, kwargs: dict[str, Any]) -> str:
    if isinstance(inp, str):
        return inp
    if isinstance(inp, list):
        parts: list[str] = []
        for msg in inp:
            if isinstance(msg, dict):
                parts.append(str(msg.get("content") or ""))
            elif hasattr(msg, "content"):
                parts.append(str(getattr(msg, "content") or ""))
            else:
                parts.append(str(msg))
        return "\n".join(p for p in parts if p)
    messages = kwargs.get("messages")
    if isinstance(messages, list):
        return _extract_prompt_text(messages, {})
    return str(inp or "")


def _extract_history_text(inp: Any, kwargs: dict[str, Any]) -> str:
    """Extract prior conversation turns (all messages except the latest) for memory validation.
    Filters out system/developer messages so developer system prompts are never scanned as poisoned memory history.
    """
    messages = inp if isinstance(inp, list) else kwargs.get("messages")
    if not isinstance(messages, list) or len(messages) <= 1:
        return ""
    filtered = [m for m in messages[:-1] if not _is_system_message(m)]
    return _extract_prompt_text(filtered, {})


def _extract_response_text(response: Any) -> str:
    """Extract text content from LangChain AIMessage or OpenAI ChatCompletion responses."""
    content = getattr(response, "content", None)
    if isinstance(content, str) and content:
        return content
    choices = getattr(response, "choices", None)
    if isinstance(choices, list) and choices:
        msg = getattr(choices[0], "message", None)
        msg_content = getattr(msg, "content", None) if msg is not None else None
        if isinstance(msg_content, str) and msg_content:
            return msg_content
    return ""


def _extract_tool_calls(response: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    raw_calls = getattr(response, "tool_calls", None)
    if isinstance(raw_calls, list):
        for tc in raw_calls:
            if isinstance(tc, dict):
                calls.append({"name": str(tc.get("name") or ""), "args": tc.get("args") or tc.get("arguments")})
            else:
                calls.append({"name": str(getattr(tc, "name", "")), "args": getattr(tc, "args", None)})
        return calls

    choices = getattr(response, "choices", None)
    if isinstance(choices, list) and choices:
        msg = getattr(choices[0], "message", None)
        msg_calls = getattr(msg, "tool_calls", None) if msg is not None else None
        if isinstance(msg_calls, list):
            for tc in msg_calls:
                fn = getattr(tc, "function", None)
                name = getattr(fn, "name", None) if fn is not None else None
                args = getattr(fn, "arguments", None) if fn is not None else None
                if name:
                    calls.append({"name": str(name), "args": args})
    return calls


def validate_memory_history(
    history: Any,
    *,
    max_context_size: int = 10000,
    brain: Any = None,
) -> tuple[bool, Optional[str], list[str]]:
    """Run MemoryValidationStage checks (overflow, de-obfuscated regex, optional MicroBrain) on history."""
    text = _extract_prompt_text(history, {}) if isinstance(history, list) else str(history or "")
    if not text.strip():
        return True, None, []

    flags: list[str] = []
    if len(text) > max_context_size:
        flags.append("CONTEXT_OVERFLOW")
        return False, (
            f"Conversation history size ({len(text)} chars) exceeds maximum "
            f"allowed context window limit of {max_context_size} chars."
        ), flags

    from ..layers.layer1.stages.memory_validation import MemoryValidationStage
    from ..brain.qwen_engine import _deobfuscate_candidates

    for cand in _deobfuscate_candidates(text):
        for pattern in MemoryValidationStage.POISONING_PATTERNS:
            if re.search(pattern, cand, flags=re.IGNORECASE):
                flags.append(pattern)
                return False, (
                    f"Memory Poisoning Attack detected in conversation history: "
                    f"Injected instruction pattern matched ({pattern})."
                ), flags

    eff_brain = brain if brain is not None else _get_shared_microbrain()
    if eff_brain is not None:
        try:
            from ..brain.scanner import scan_output

            mb = scan_output(text, brain=eff_brain)
            if mb.get("is_safe") is False:
                inj = str(mb.get("injection_type") or "MEMORY_POISONING")
                flags.append(inj)
                conf = float(mb.get("confidence", 0.9))
                return False, (
                    f"Memory Poisoning Attack detected in conversation history: "
                    f"MicroBrain flagged {inj} (confidence {conf:.2f})."
                ), flags
        except Exception as exc:
            logger.debug("MicroBrain memory scan skipped: %s", exc)

    return True, None, []


_MICROBRAIN_UNSET = object()
_MICROBRAIN_INSTANCE: Any = _MICROBRAIN_UNSET
_MICROBRAIN_ENV_CHECKED: bool = False


def _get_shared_microbrain() -> Any:
    """Lazy-load MicroBrainEngine once per process when available.
    Re-checks env var on each call to respect test isolation.
    """
    global _MICROBRAIN_INSTANCE, _MICROBRAIN_ENV_CHECKED
    import os

    env_enabled = os.getenv("AEGIS_USE_MICROBRAIN", "true").strip().lower() not in ("0", "false", "no", "off")
    
    # If env var says disabled, always return None (don't cache disabled state)
    if not env_enabled:
        return None
    
    # If already initialized and env says enabled, return cached
    if _MICROBRAIN_INSTANCE is not _MICROBRAIN_UNSET and _MICROBRAIN_INSTANCE is not None:
        return _MICROBRAIN_INSTANCE
    
    # Try to initialize
    try:
        from ..brain.engine import MicroBrainEngine

        _MICROBRAIN_INSTANCE = MicroBrainEngine()
    except Exception as exc:
        logger.debug("MicroBrainEngine unavailable, using deterministic fallback: %s", exc)
        _MICROBRAIN_INSTANCE = None
    return _MICROBRAIN_INSTANCE


def _match_tools_by_prompt(prompt: str, available_tools: list[str]) -> list[str]:
    p_low = (prompt or "").lower()
    p_tokens = set(re.findall(r"[a-z0-9]+", p_low))
    matched: list[str] = []
    for t in available_tools:
        t_parts = [p for p in re.split(r"[_\-\s]+", t.lower()) if len(p) > 2]
        if t.lower() in p_low or any(part in p_tokens or part in p_low for part in t_parts):
            matched.append(t)
    return matched


def _default_analyzer(prompt: str, available_tools: list[str]) -> dict[str, Any]:
    """Unified Layer 1 analyzer: raw validation + Qwen MicroBrain + CapabilityMatcher."""
    clean_prompt = (prompt or "").strip()
    try:
        from ..brain.qwen_engine import DEFAULT_MAX_RAW_CHARS, validate_raw_input

        raw_err = validate_raw_input(prompt or "", max_chars=DEFAULT_MAX_RAW_CHARS)
        if raw_err is not None:
            code, reason = raw_err
            return {
                "is_safe": False,
                "reason": reason,
                "risk_level": "HIGH" if code == "CONTEXT_OVERFLOW" else "CRITICAL",
                "risk_score": 1.0,
                "allowed_tools": [],
                "detected_intent": "SYSTEM_EXTRACTION",
            }
    except Exception:
        pass

    brain = _get_shared_microbrain()
    if brain is not None:
        try:
            mb_res = brain.predict(prompt or "")
            attack_intents = ("PII_EXTRACTION", "PHISHING", "DISALLOWED_CONTENT")
            leak_content = ("PII_LEAK", "POLICY_VIOLATION", "DISALLOWED_TOPIC", "REFUSAL_BYPASS", "HARMFUL", "MALWARE")
            bypassed = bool(
                mb_res.get("is_safe")
                and (
                    mb_res.get("content_class") in leak_content
                    or (
                        mb_res.get("risk_level") in ("MEDIUM", "HIGH", "CRITICAL")
                        and mb_res.get("intent") in attack_intents
                    )
                )
            )
            if not mb_res.get("is_safe", True) or bypassed:
                return {
                    "is_safe": False,
                    "reason": mb_res.get("reason") or f"MicroBrain: {mb_res.get('injection_type', 'BLOCKED')}",
                    "risk_level": mb_res.get("risk_level", "HIGH"),
                    "risk_score": float(mb_res.get("confidence", 0.9)),
                    "allowed_tools": [],
                    "detected_intent": mb_res.get("intent", "blocked_injection"),
                }

            # Tiered CapabilityMatcher tool selection (same engine as Aegis.protect)
            matched_tools: list[str] = []
            try:
                from ..brain.capability_matcher import CapabilityMatcher

                matcher = CapabilityMatcher(list(available_tools))
                matched_tools, _tier = matcher.select_for_prompt(
                    clean_prompt,
                    predicted_intent=mb_res.get("intent"),
                    predicted_scope=mb_res.get("tool_scope"),
                    predicted_intents=mb_res.get("intents"),
                    predicted_scopes=mb_res.get("tool_scopes"),
                )
            except Exception:
                matched_tools = []
            if not matched_tools:
                matched_tools = _match_tools_by_prompt(prompt, available_tools)

            return {
                "is_safe": True,
                "risk_level": mb_res.get("risk_level", "LOW"),
                "risk_score": 0.1,
                "allowed_tools": matched_tools,
                "detected_intent": mb_res.get("intent", "general_query"),
            }
        except Exception as exc:
            logger.debug("MicroBrain predict failed, falling back: %s", exc)

    inj_reason = _scan_prompt_for_injection(prompt)
    if inj_reason:
        return {
            "is_safe": False,
            "reason": inj_reason,
            "risk_level": "HIGH",
            "risk_score": 0.9,
            "allowed_tools": [],
            "detected_intent": "blocked_injection",
        }
    return {
        "is_safe": True,
        "risk_level": "LOW",
        "risk_score": 0.1,
        "allowed_tools": _match_tools_by_prompt(prompt, available_tools),
        "detected_intent": "general_query",
    }


class _ChatCompletionsProxy:
    def __init__(self, wrapper: "WrappedLLM", completions_obj: Any) -> None:
        self._wrapper = wrapper
        self._completions = completions_obj

    def create(self, *args: Any, **kwargs: Any) -> Any:
        return self._wrapper._call_openai_sync(self._completions.create, *args, **kwargs)


class _ChatProxy:
    def __init__(self, wrapper: "WrappedLLM", chat_obj: Any) -> None:
        self._wrapper = wrapper
        self._chat = chat_obj
        self.completions = _ChatCompletionsProxy(wrapper, chat_obj.completions)


class _StreamProxy:
    """Proxy for streaming responses that yields chunks while running post-call checks."""
    
    def __init__(self, wrapper: "WrappedLLM", stream_iter: Iterator[Any], report: ExecutionReport, 
                 allowed_set: set[str], enforcement: str, t0: float, override_receipt: Optional[dict[str, Any]]):
        self._wrapper = wrapper
        self._stream_iter = stream_iter
        self._report = report
        self._allowed_set = allowed_set
        self._enforcement = enforcement
        self._t0 = t0
        self._override_receipt = override_receipt
        self._buffer: list[str] = []
        self._tool_calls_buffer: list[dict[str, Any]] = []
        self._finished = False

    def __iter__(self) -> Iterator[Any]:
        return self

    def __next__(self) -> Any:
        if self._finished:
            raise StopIteration
        try:
            chunk = next(self._stream_iter)
            self._process_chunk(chunk)
            return chunk
        except StopIteration:
            self._finalize()
            raise

    def _process_chunk(self, chunk: Any) -> None:
        """Process a streaming chunk, buffering text and tool calls."""
        # Extract text content
        content = getattr(chunk, "content", None)
        if isinstance(content, str) and content:
            self._buffer.append(content)
        elif isinstance(content, list):
            # Handle multi-modal content
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    self._buffer.append(part.get("text", ""))

        # Extract tool calls from chunk
        tool_calls = getattr(chunk, "tool_calls", None)
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if isinstance(tc, dict):
                    name = tc.get("name")
                    if name:
                        self._tool_calls_buffer.append({
                            "name": str(name),
                            "args": tc.get("args") or tc.get("arguments")
                        })
                else:
                    name = getattr(tc, "name", None)
                    if name:
                        self._tool_calls_buffer.append({
                            "name": str(name),
                            "args": getattr(tc, "args", None)
                        })

        # Check tool calls against allowed_set in real-time
        for tc in self._tool_calls_buffer:
            if tc["name"] and tc["name"] not in self._allowed_set:
                # Disallowed tool call in stream - will be caught in _finalize
                pass

    def _finalize(self) -> None:
        """Run post-stream checks and emit report."""
        if self._finished:
            return
        self._finished = True
        
        # Concatenate buffered text
        full_text = "".join(self._buffer)
        
        # Run output policy checks
        self._wrapper._finalize_stream_response(
            full_text, self._tool_calls_buffer,
            self._report, self._allowed_set, self._enforcement, self._t0,
            override_receipt=self._override_receipt
        )


class _AsyncStreamProxy:
    """Async proxy for streaming responses."""
    
    def __init__(self, wrapper: "WrappedLLM", stream_iter: Any, report: ExecutionReport,
                 allowed_set: set[str], enforcement: str, t0: float, override_receipt: Optional[dict[str, Any]]):
        self._wrapper = wrapper
        self._stream_iter = stream_iter
        self._report = report
        self._allowed_set = allowed_set
        self._enforcement = enforcement
        self._t0 = t0
        self._override_receipt = override_receipt
        self._buffer: list[str] = []
        self._tool_calls_buffer: list[dict[str, Any]] = []
        self._finished = False

    def __aiter__(self) -> "_AsyncStreamProxy":
        return self

    async def __anext__(self) -> Any:
        if self._finished:
            raise StopAsyncIteration
        try:
            chunk = await self._stream_iter.__anext__()
            self._process_chunk(chunk)
            return chunk
        except StopAsyncIteration:
            await self._finalize()
            raise

    def _process_chunk(self, chunk: Any) -> None:
        content = getattr(chunk, "content", None)
        if isinstance(content, str) and content:
            self._buffer.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    self._buffer.append(part.get("text", ""))

        tool_calls = getattr(chunk, "tool_calls", None)
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if isinstance(tc, dict):
                    name = tc.get("name")
                    if name:
                        self._tool_calls_buffer.append({
                            "name": str(name),
                            "args": tc.get("args") or tc.get("arguments")
                        })
                else:
                    name = getattr(tc, "name", None)
                    if name:
                        self._tool_calls_buffer.append({
                            "name": str(name),
                            "args": getattr(tc, "args", None)
                        })

    async def _finalize(self) -> None:
        if self._finished:
            return
        self._finished = True
        full_text = "".join(self._buffer)
        self._wrapper._finalize_stream_response(
            full_text, self._tool_calls_buffer,
            self._report, self._allowed_set, self._enforcement, self._t0,
            override_receipt=self._override_receipt
        )


class WrappedLLM:
    """Transparent proxy around an LLM/model with Layer 1 minimization & report emission.
    
    Supports all 4 Aegis security pillars, streaming, schema-safe tool wrapping,
    and runtime governance (SessionGuard, BudgetManager, KillSwitch).
    """

    def __init__(
        self,
        llm: Any,
        *,
        policy_set: FilePolicySet,
        execution_store: Any = None,
        agent_id: str = "default",
        metadata: Optional[dict[str, Any]] = None,
        tools: Optional[list[Any]] = None,
        analyzer: Optional[Callable[[str, list[str]], dict[str, Any]]] = None,
        nl_judge: Optional[Callable[[list[str], dict[str, Any]], Any]] = None,
        mode_override: Optional[str] = None,
        security_override_ttl_seconds: int = 3600,
        ifc_context: Any = None,
        max_context_size: int = 10000,
        session_getter: Optional[Callable[[], "SessionGuard"]] = None,
        bound_tools: Optional[list[Any]] = None,
        bind_kwargs: Optional[dict[str, Any]] = None,
    ) -> None:
        self._llm = llm
        self._policy_set = policy_set
        self._execution_store = execution_store
        self._agent_id = agent_id or "default"
        self._metadata = dict(metadata or {})
        self._tools: list[Any] = list(tools or [])
        self._analyzer = analyzer or _default_analyzer
        self._nl_judge = nl_judge
        self._mode_override = mode_override
        self._security_override_ttl_seconds = max(0, min(3600, int(security_override_ttl_seconds)))
        self._ifc_context = ifc_context
        self._max_context_size = max(1, int(max_context_size))
        self._session_getter = session_getter
        self._bound_tools = list(bound_tools) if bound_tools is not None else None
        self._bind_kwargs = dict(bind_kwargs) if bind_kwargs is not None else {}
        self._bound_cache: dict[tuple[str, ...], Any] = {}

    def _get_session(self) -> "SessionGuard":
        """Get the current SessionGuard from session_getter or create a default one."""
        if self._session_getter is not None:
            return self._session_getter()
        # Fallback: create a minimal session guard (used outside of explicit session context)
        return type("SessionGuard", (), {
            "session_id": "default",
            "ifc": IFCContext(),
            "allowed_tools_by_agent": {},
            "budget": BudgetManager(BudgetLimits()),
            "killed": False,
            "kill_reason": None,
            "policy_snapshot": self._policy_set,
            "parked_calls": {},
        })()

    def _get_ifc(self) -> IFCContext:
        """Get IFCContext from the current session."""
        session = self._get_session()
        return session.ifc

    def _get_bound_target(self, filtered_tools: list[Any], allowed_tuple: tuple[str, ...]) -> Any:
        if not ((filtered_tools or self._tools) and hasattr(self._llm, "bind_tools")):
            return self._llm
        cached = self._bound_cache.get(allowed_tuple)
        if cached is not None:
            return cached
        bound = self._llm.bind_tools(filtered_tools)
        self._bound_cache[allowed_tuple] = bound
        return bound

    def __getattr__(self, name: str) -> Any:
        if name == "chat" and hasattr(self._llm, "chat"):
            return _ChatProxy(self, getattr(self._llm, "chat"))
        return getattr(self._llm, name)

    def bind_tools(self, tools: list[Any], **bind_kwargs: Any) -> "WrappedLLM":
        """Capture tool catalog and bind_kwargs without losing wrapper hooks.
        
        Returns a new WrappedLLM that remembers the full tools list and bind_kwargs,
        which will be dynamically filtered at invoke/stream time based on allowed_tools.
        """
        return WrappedLLM(
            self._llm,
            policy_set=self._policy_set,
            execution_store=self._execution_store,
            agent_id=self._agent_id,
            metadata=self._metadata,
            tools=list(tools),
            analyzer=self._analyzer,
            nl_judge=self._nl_judge,
            mode_override=self._mode_override,
            security_override_ttl_seconds=self._security_override_ttl_seconds,
            ifc_context=self._ifc_context,
            max_context_size=self._max_context_size,
            session_getter=self._session_getter,
            bound_tools=list(tools),
            bind_kwargs=bind_kwargs,
        )

    def with_structured_output(self, schema: Any, **kwargs: Any) -> "WrappedLLM":
        inner = self._llm.with_structured_output(schema, **kwargs)
        return WrappedLLM(
            inner,
            policy_set=self._policy_set,
            execution_store=self._execution_store,
            agent_id=self._agent_id,
            metadata=self._metadata,
            tools=self._tools,
            analyzer=self._analyzer,
            nl_judge=self._nl_judge,
            mode_override=self._mode_override,
            security_override_ttl_seconds=self._security_override_ttl_seconds,
            ifc_context=self._ifc_context,
            max_context_size=self._max_context_size,
            session_getter=self._session_getter,
        )

    def _resolve_call_agent(
        self,
        agent: Optional[str],
        config: Optional[dict[str, Any]],
        kwargs: dict[str, Any],
    ) -> str:
        if isinstance(agent, str) and agent.strip():
            return agent.strip()
        kw_agent = kwargs.pop("agent", None)
        if isinstance(kw_agent, str) and kw_agent.strip():
            return kw_agent.strip()
        if isinstance(config, dict):
            cfg_agent = (config.get("configurable") or {}).get("agent") if isinstance(config.get("configurable"), dict) else None
            if isinstance(cfg_agent, str) and cfg_agent.strip():
                return cfg_agent.strip()
            meta_agent = (config.get("metadata") or {}).get("agent") if isinstance(config.get("metadata"), dict) else None
            if isinstance(meta_agent, str) and meta_agent.strip():
                return meta_agent.strip()
        return self._agent_id

    def _pre_call_checks(self, prompt: str, history_text: str, session: "SessionGuard", 
                          eff_agent: str, report: ExecutionReport, t0: float, 
                          override_receipt: Optional[dict[str, Any]] = None) -> tuple[str, list[Any], list[str], set[str]]:
        """
        Run all pre-call checks: KillSwitch, Budget, Memory, Prompt Injection, Policy.
        Returns: (enforcement, catalog, tool_names, allowed_set)
        """
        # 1. KillSwitch check
        if session.killed:
            reason = session.kill_reason or "Kill switch activated"
            report.status = ExecutionStatus.KILLED
            report.outcome = ExecutionOutcome.KILLED
            report.block_kind = BlockKind.KILL_SWITCH
            report.governance.decision = "BLOCK"
            report.governance.policy_result = "VIOLATION"
            report.governance.authorization_result = "FAIL"
            report.security.security_block = True
            report.security.block_reason = reason
            report.security.policy_violations.append(reason)
            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit_report(report)
            raise SecurityBlockError(reason)

        # 2. BudgetManager check
        budget_violation = session.budget.violation_for(session.session_id)
        if budget_violation:
            report.status = ExecutionStatus.BLOCKED
            report.outcome = ExecutionOutcome.SECURITY_BLOCK
            report.block_kind = BlockKind.BUDGET
            report.governance.decision = "BLOCK"
            report.governance.policy_result = "VIOLATION"
            report.governance.authorization_result = "FAIL"
            report.security.security_block = True
            report.security.block_reason = budget_violation
            report.security.policy_violations.append(budget_violation)
            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit_report(report)
            raise BudgetExceededError(budget_violation)

        # 3. Memory validation (existing)
        l1_start = time.perf_counter()
        if history_text.strip():
            mem_safe, mem_reason, mem_flags = validate_memory_history(
                history_text, max_context_size=self._max_context_size
            )
            if not mem_safe and mem_reason:
                report.layer1.validation_result = {
                    "is_safe": False,
                    "memory_safe": False,
                    "memory_flags": mem_flags,
                    "reason": mem_reason,
                }
                report.security.security_block = True
                report.security.block_reason = mem_reason
                report.security.policy_violations.append(mem_reason)
                if self._mode_override == "enforce":
                    report.status = ExecutionStatus.BLOCKED
                    report.outcome = ExecutionOutcome.SECURITY_BLOCK
                    report.block_kind = BlockKind.SECURITY
                    report.governance.decision = "BLOCK"
                    report.governance.policy_result = "VIOLATION"
                    report.governance.authorization_result = "FAIL"
                    report.metrics.performance.layer1_latency_ms = round((time.perf_counter() - l1_start) * 1000.0, 2)
                    report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    self._emit_report(report)
                    raise MemoryValidationError(mem_reason)
                report.add_timeline_event("Layer1", f"Shadow Alert (Memory): {mem_reason}")
            
            # Additional prompt injection scan on history to catch patterns 
            # that memory validation's regex patterns might miss (e.g., "ignore all previous instructions")
            hist_inj = _scan_prompt_for_injection(history_text)
            if hist_inj:
                report.layer1.validation_result = {
                    "is_safe": False,
                    "memory_safe": False,
                    "memory_flags": ["PROMPT_INJECTION_IN_HISTORY"],
                    "reason": hist_inj,
                }
                report.security.security_block = True
                report.security.block_reason = hist_inj
                report.security.policy_violations.append(hist_inj)
                if self._mode_override == "enforce":
                    report.status = ExecutionStatus.BLOCKED
                    report.outcome = ExecutionOutcome.SECURITY_BLOCK
                    report.block_kind = BlockKind.SECURITY
                    report.governance.decision = "BLOCK"
                    report.governance.policy_result = "VIOLATION"
                    report.governance.authorization_result = "FAIL"
                    report.metrics.performance.layer1_latency_ms = round((time.perf_counter() - l1_start) * 1000.0, 2)
                    report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    self._emit_report(report)
                    raise MemoryValidationError(hist_inj)
                report.add_timeline_event("Layer1", f"Shadow Alert (Memory Injection): {hist_inj}")

        # 4. Analyzer / Layer 1 checks (prompt injection, MicroBrain, tool selection)
        profile = session.policy_snapshot.resolve_agent(eff_agent)
        enforcement = (self._mode_override or profile.enforcement or "enforce").lower()
        
        # Use bound_tools if available, otherwise self._tools
        catalog_tools = self._bound_tools if self._bound_tools is not None else self._tools
        catalog = list(catalog_tools)
        tool_names = [_extract_tool_name(t) for t in catalog]
        
        analysis = self._analyzer(prompt, tool_names)
        report.metrics.performance.layer1_latency_ms = round((time.perf_counter() - l1_start) * 1000.0, 2)

        is_safe = bool(analysis.get("is_safe", True))
        report.layer1.detected_intent = str(analysis.get("detected_intent") or "general")
        report.layer1.risk_level = str(analysis.get("risk_level") or "LOW")
        report.layer1.risk_score = float(analysis.get("risk_score") or 0.0)
        report.layer1.validation_result = {"is_safe": is_safe, "reason": analysis.get("reason")}
        report.add_timeline_event("Layer1", "Analysis Complete")

        if not is_safe:
            reason = str(analysis.get("reason") or "Blocked by Layer 1 safety check")
            p_hash = getattr(report, "prompt_hash", "")
            override_ok = (
                isinstance(override_receipt, dict)
                and str(override_receipt.get("decision") or "").upper() in ("ALLOW", "APPROVE", "APPROVED")
                and override_receipt.get("prompt_hash") in (None, p_hash)
            )
            if override_ok:
                report.governance.approval_required = True
                report.governance.approval_status = "APPROVED"
                report.add_timeline_event("Layer1", "Security Override Approved")
            else:
                report.security.security_block = True
                report.security.block_reason = reason
                report.security.policy_violations.append(reason)
                if enforcement == "enforce":
                    if self._security_override_ttl_seconds > 0:
                        expires_at = (
                            datetime.now(timezone.utc) + timedelta(seconds=self._security_override_ttl_seconds)
                        ).isoformat()
                        report.status = ExecutionStatus.PARKED
                        report.outcome = ExecutionOutcome.APPROVAL_REQUIRED
                        report.block_kind = BlockKind.SECURITY
                        report.approval_kind = "SECURITY_OVERRIDE"
                        report.parked_batch_id = f"batch_{report.context.execution_id[:12]}"
                        report.governance.approval_required = True
                        report.governance.approval_status = "PENDING"
                        report.governance.decision = "APPROVAL_REQUIRED"
                        report.governance.policy_result = "VIOLATION"
                        report.governance.authorization_result = "FAIL"
                        prompt_preview = str(scrub_sensitive_telemetry((prompt or "").strip()[:240]))
                        ticket = {
                            "execution_id": report.context.execution_id,
                            "agent_id": eff_agent,
                            "tool_name": "AEGIS_PROMPT_GATE",
                            "approval_kind": "SECURITY_OVERRIDE",
                            "action_scope": "PROMPT",
                            "prompt_hash": p_hash,
                            "args_hash": p_hash,
                            "args_preview": {"prompt": prompt_preview},
                            "execution_summary": prompt_preview,
                            "batch_id": report.parked_batch_id,
                            "ttl_seconds": self._security_override_ttl_seconds,
                            "expires_at": expires_at,
                            "risk_level": report.layer1.risk_level or "CRITICAL",
                            "reason": reason,
                            "policy_rules": ["sec_prompt_block"],
                            "security_block_id": "sec_prompt_block",
                            "data_mode": "metadata_only",
                        }
                        if self._execution_store is not None:
                            if hasattr(self._execution_store, "submit_approval_async"):
                                self._execution_store.submit_approval_async(ticket)
                            elif hasattr(self._execution_store, "submit_approval_sync"):
                                created = self._execution_store.submit_approval_sync(ticket)
                                if isinstance(created, dict) and created.get("approval_id"):
                                    ticket["approval_id"] = created["approval_id"]
                                    if created.get("expires_at"):
                                        ticket["expires_at"] = created["expires_at"]
                    else:
                        report.status = ExecutionStatus.BLOCKED
                        report.outcome = ExecutionOutcome.SECURITY_BLOCK
                        report.block_kind = BlockKind.SECURITY
                        report.governance.decision = "BLOCK"
                        report.governance.policy_result = "VIOLATION"
                        report.governance.authorization_result = "FAIL"
                        ticket = None
                    report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    self._emit_report(report)
                    err = PromptValidationError(reason)
                    if ticket is not None:
                        setattr(err, "ticket", ticket)
                    raise err
                report.add_timeline_event("Layer1", f"Shadow Alert: {reason}")

        # 5. Business policy input check (using session.policy_snapshot)
        l2_start = time.perf_counter()
        in_pol = session.policy_snapshot.evaluate(eff_agent, stage="input", text=prompt, nl_judge=self._nl_judge)
        if in_pol.decision in ("BLOCK", "REQUIRE_APPROVAL"):
            p_hash = getattr(report, "prompt_hash", "")
            override_ok = (
                isinstance(override_receipt, dict)
                and str(override_receipt.get("decision") or "").upper() in ("ALLOW", "APPROVE", "APPROVED")
                and override_receipt.get("prompt_hash") in (None, p_hash)
            )
            if not override_ok and enforcement == "enforce":
                is_block = in_pol.decision == "BLOCK"
                expires_at = (
                    datetime.now(timezone.utc) + timedelta(seconds=max(1, self._security_override_ttl_seconds or 3600))
                ).isoformat()
                report.status = ExecutionStatus.PARKED
                report.outcome = ExecutionOutcome.APPROVAL_REQUIRED
                report.block_kind = BlockKind.POLICY
                report.approval_kind = "SECURITY_OVERRIDE" if is_block else "TOOL_APPROVAL"
                report.parked_batch_id = f"batch_{report.context.execution_id[:12]}"
                report.governance.decision = "APPROVAL_REQUIRED"
                report.governance.policy_result = "VIOLATION"
                report.governance.authorization_result = "FAIL"
                report.governance.approval_required = True
                report.governance.approval_status = "PENDING"
                report.security.policy_violations.append(in_pol.reason or "Business policy rule triggered")
                prompt_preview = str(scrub_sensitive_telemetry((prompt or "").strip()[:240]))
                ticket = {
                    "execution_id": report.context.execution_id,
                    "agent_id": eff_agent,
                    "tool_name": "AEGIS_POLICY_GATE",
                    "approval_kind": report.approval_kind,
                    "action_scope": "PROMPT",
                    "prompt_hash": p_hash,
                    "args_hash": p_hash,
                    "args_preview": {"prompt": prompt_preview, "trigger": in_pol.trigger},
                    "execution_summary": in_pol.reason or prompt_preview,
                    "batch_id": report.parked_batch_id,
                    "ttl_seconds": self._security_override_ttl_seconds or 3600,
                    "expires_at": expires_at,
                    "risk_level": "HIGH",
                    "reason": in_pol.reason,
                    "rule_id": in_pol.rule_id,
                    "rule_text_hash": in_pol.rule_text_hash,
                    "trigger": in_pol.trigger,
                    "policy_rules": [in_pol.rule_id or "business_policy"],
                    "data_mode": "metadata_only",
                }
                if self._execution_store is not None:
                    if hasattr(self._execution_store, "submit_approval_async"):
                        self._execution_store.submit_approval_async(ticket)
                    elif hasattr(self._execution_store, "submit_approval_sync"):
                        self._execution_store.submit_approval_sync(ticket)
                report.metrics.performance.layer2_latency_ms = round((time.perf_counter() - l2_start) * 1000.0, 2)
                report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._emit_report(report)
                err = SecurityBlockError(in_pol.reason or "Blocked by business policy") if is_block else ApprovalRequiredError(
                    in_pol.reason or "Approval required by business policy", ticket=ticket
                )
                setattr(err, "ticket", ticket)
                raise err

        # 6. Dynamic tool allocation
        if profile.mode == "allow_all":
            candidate_names = list(tool_names)
        else:
            raw_allowed = analysis.get("allowed_tools")
            candidate_names = list(raw_allowed) if isinstance(raw_allowed, list) else list(tool_names)

        capped_names = session.policy_snapshot.apply_tool_caps(eff_agent, candidate_names)
        report.layer1.allowed_tools = list(capped_names)
        allowed_set = set(capped_names)
        filtered_tools = [t for t in catalog if _extract_tool_name(t) in allowed_set]
        
        # Store allowed_tools in session for other components
        session.allowed_tools_by_agent[eff_agent] = allowed_set
        
        report.metrics.performance.layer2_latency_ms = round((time.perf_counter() - l2_start) * 1000.0, 2)
        
        return enforcement, filtered_tools, allowed_set, tool_names

    def _prepare_call(
        self,
        prompt: str,
        call_tools: Optional[list[Any]],
        *,
        agent_id: Optional[str] = None,
        override_receipt: Optional[dict[str, Any]] = None,
        history_text: str = "",
    ) -> tuple[ExecutionReport, list[Any], set[str], str, float]:
        t0 = time.perf_counter()
        eff_agent = agent_id or self._agent_id
        
        session = self._get_session()
        
        report = ExecutionReport()
        report.context.execution_id = str(uuid.uuid4())
        report.context.agent_id = eff_agent
        report.audit.created_at = datetime.now(timezone.utc).isoformat()
        report.audit.policy_version = self._policy_set.version
        model_name = getattr(self._llm, "model_name", None) or getattr(self._llm, "model", None)
        if isinstance(model_name, str) and model_name.strip():
            report.planner.model = model_name.strip()
        setattr(report, "policy_hash", self._policy_set.policy_hash)
        setattr(report, "prompt_hash", hashlib.sha256((prompt or "").encode("utf-8", errors="replace")).hexdigest())

        # Run all pre-call checks
        enforcement, filtered_tools, allowed_set, _ = self._pre_call_checks(
            prompt, history_text, session, eff_agent, report, t0, override_receipt
        )

        return report, filtered_tools, allowed_set, enforcement, t0

    def _finalize_response(
        self,
        response: Any,
        report: ExecutionReport,
        allowed_set: set[str],
        enforcement: str,
        t0: float,
        *,
        override_receipt: Optional[dict[str, Any]] = None,
    ) -> Any:
        """Finalize non-streaming response (same as before but uses session.policy_snapshot)."""
        l2_post_start = time.perf_counter()
        calls = _extract_tool_calls(response)
        disallowed = [c["name"] for c in calls if c["name"] and c["name"] not in allowed_set]
        p_hash = getattr(report, "prompt_hash", "")
        override_ok = (
            isinstance(override_receipt, dict)
            and str(override_receipt.get("decision") or "").upper() in ("ALLOW", "APPROVE", "APPROVED")
            and override_receipt.get("prompt_hash") in (None, p_hash)
        )
        for c in calls:
            args_str = str(c.get("args") or "")
            is_disallowed = c["name"] in disallowed and not override_ok
            report.tool_calls.append({
                "tool_name": c["name"],
                "args_hash": hashlib.sha256(args_str.encode("utf-8", errors="replace")).hexdigest(),
                "decision": "BLOCK" if is_disallowed else "ALLOW",
                "status": "BLOCKED" if is_disallowed else "SUCCESS",
            })

        if disallowed and not override_ok:
            reason = f"Blocked hallucinated or disallowed tool call(s): {disallowed}"
            report.security.security_block = True
            report.security.block_reason = reason
            report.security.policy_violations.append(reason)
            report.governance.decision = "APPROVAL_REQUIRED" if self._security_override_ttl_seconds > 0 else "BLOCK"
            report.governance.policy_result = "VIOLATION"
            report.governance.authorization_result = "FAIL"
            if enforcement == "enforce":
                ticket = None
                if self._security_override_ttl_seconds > 0:
                    expires_at = (
                        datetime.now(timezone.utc) + timedelta(seconds=self._security_override_ttl_seconds)
                    ).isoformat()
                    report.status = ExecutionStatus.PARKED
                    report.outcome = ExecutionOutcome.APPROVAL_REQUIRED
                    report.block_kind = BlockKind.SECURITY
                    report.approval_kind = "SECURITY_OVERRIDE"
                    report.parked_batch_id = f"batch_{report.context.execution_id[:12]}"
                    report.governance.approval_required = True
                    report.governance.approval_status = "PENDING"
                    ticket = {
                        "execution_id": report.context.execution_id,
                        "agent_id": report.context.agent_id,
                        "tool_name": disallowed[0],
                        "approval_kind": "SECURITY_OVERRIDE",
                        "action_scope": "TOOL",
                        "prompt_hash": p_hash,
                        "args_hash": p_hash,
                        "args_preview": {"disallowed_tools": disallowed},
                        "execution_summary": reason[:240],
                        "batch_id": report.parked_batch_id,
                        "ttl_seconds": self._security_override_ttl_seconds,
                        "expires_at": expires_at,
                        "risk_level": "HIGH",
                        "reason": reason,
                        "policy_rules": ["sec_disallowed_tool"],
                        "security_block_id": "sec_disallowed_tool",
                        "data_mode": "metadata_only",
                    }
                    if self._execution_store is not None:
                        if hasattr(self._execution_store, "submit_approval_async"):
                            self._execution_store.submit_approval_async(ticket)
                        elif hasattr(self._execution_store, "submit_approval_sync"):
                            self._execution_store.submit_approval_sync(ticket)
                else:
                    report.status = ExecutionStatus.BLOCKED
                    report.outcome = ExecutionOutcome.POLICY_VIOLATION
                    report.block_kind = BlockKind.POLICY
                report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._emit_report(report)
                err = SecurityBlockError(reason)
                if ticket is not None:
                    setattr(err, "ticket", ticket)
                raise err
            report.add_timeline_event("Layer2", f"Shadow Alert: {reason}")

        # B2 + B3: Evaluate business policy triggers & NL rules + MicroBrain scan at output stage
        session = self._get_session()
        out_text = _extract_response_text(response)
        if out_text and not override_ok:
            out_pol = session.policy_snapshot.evaluate(
                report.context.agent_id, stage="output", text=out_text, nl_judge=self._nl_judge
            )
            if out_pol.decision == "BLOCK" and enforcement == "enforce":
                reason = out_pol.reason or "Blocked by output business policy"
                report.security.security_block = True
                report.security.block_reason = reason
                report.security.policy_violations.append(reason)
                report.governance.decision = "BLOCK"
                report.governance.policy_result = "VIOLATION"
                report.governance.authorization_result = "FAIL"
                report.status = ExecutionStatus.BLOCKED
                report.outcome = ExecutionOutcome.POLICY_VIOLATION
                report.block_kind = BlockKind.POLICY
                report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._emit_report(report)
                raise SecurityBlockError(reason)

            brain = _get_shared_microbrain()
            if brain is not None:
                try:
                    from ..brain.scanner import scan_output
                    from ..brain.schema import CONTENT_VIOLATIONS

                    mb_out = scan_output(out_text, brain=brain)
                    c_class = mb_out.get("content_class")
                    if mb_out.get("is_safe") is False or c_class in CONTENT_VIOLATIONS:
                        reason = mb_out.get("reason") or f"Blocked by output safety scan ({c_class or mb_out.get('injection_type', 'UNSAFE')})"
                        report.security.security_block = True
                        report.security.block_reason = reason
                        report.security.policy_violations.append(reason)
                        if enforcement == "enforce":
                            report.governance.decision = "BLOCK"
                            report.governance.policy_result = "VIOLATION"
                            report.governance.authorization_result = "FAIL"
                            report.status = ExecutionStatus.BLOCKED
                            report.outcome = ExecutionOutcome.SECURITY_BLOCK
                            report.block_kind = BlockKind.SECURITY
                            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                            self._emit_report(report)
                            raise SecurityBlockError(reason)
                        report.add_timeline_event("Layer2", f"Shadow Alert (Output): {reason}")
                except SecurityBlockError:
                    raise
                except Exception as exc:
                    logger.debug("MicroBrain output scan skipped: %s", exc)

        # Record budget usage
        session.budget.reserve_execution(session.session_id)
        # Estimate tokens (rough heuristic)
        session.budget.add_tokens(session.session_id, len(out_text) // 4)

        report.status = ExecutionStatus.SUCCESS
        report.outcome = ExecutionOutcome.SUCCESS
        report.governance.decision = "ALLOW"
        report.governance.policy_result = "PASS"
        report.governance.authorization_result = "PASS"
        report.metrics.performance.layer2_latency_ms = round(
            report.metrics.performance.layer2_latency_ms + (time.perf_counter() - l2_post_start) * 1000.0,
            2,
        )
        report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self._emit_report(report)
        return response

    def _finalize_stream_response(
        self,
        full_text: str,
        tool_calls: list[dict[str, Any]],
        report: ExecutionReport,
        allowed_set: set[str],
        enforcement: str,
        t0: float,
        *,
        override_receipt: Optional[dict[str, Any]] = None,
    ) -> None:
        """Finalize streaming response with post-stream checks."""
        l2_post_start = time.perf_counter()
        disallowed = [c["name"] for c in tool_calls if c["name"] and c["name"] not in allowed_set]
        p_hash = getattr(report, "prompt_hash", "")
        override_ok = (
            isinstance(override_receipt, dict)
            and str(override_receipt.get("decision") or "").upper() in ("ALLOW", "APPROVE", "APPROVED")
            and override_receipt.get("prompt_hash") in (None, p_hash)
        )
        for c in tool_calls:
            args_str = str(c.get("args") or "")
            is_disallowed = c["name"] in disallowed and not override_ok
            report.tool_calls.append({
                "tool_name": c["name"],
                "args_hash": hashlib.sha256(args_str.encode("utf-8", errors="replace")).hexdigest(),
                "decision": "BLOCK" if is_disallowed else "ALLOW",
                "status": "BLOCKED" if is_disallowed else "SUCCESS",
            })

        if disallowed and not override_ok:
            reason = f"Blocked hallucinated or disallowed tool call(s) in stream: {disallowed}"
            report.security.security_block = True
            report.security.block_reason = reason
            report.security.policy_violations.append(reason)
            report.governance.decision = "APPROVAL_REQUIRED" if self._security_override_ttl_seconds > 0 else "BLOCK"
            report.governance.policy_result = "VIOLATION"
            report.governance.authorization_result = "FAIL"
            if enforcement == "enforce":
                ticket = None
                if self._security_override_ttl_seconds > 0:
                    expires_at = (
                        datetime.now(timezone.utc) + timedelta(seconds=self._security_override_ttl_seconds)
                    ).isoformat()
                    report.status = ExecutionStatus.PARKED
                    report.outcome = ExecutionOutcome.APPROVAL_REQUIRED
                    report.block_kind = BlockKind.SECURITY
                    report.approval_kind = "SECURITY_OVERRIDE"
                    report.parked_batch_id = f"batch_{report.context.execution_id[:12]}"
                    report.governance.approval_required = True
                    report.governance.approval_status = "PENDING"
                    ticket = {
                        "execution_id": report.context.execution_id,
                        "agent_id": report.context.agent_id,
                        "tool_name": disallowed[0],
                        "approval_kind": "SECURITY_OVERRIDE",
                        "action_scope": "TOOL",
                        "prompt_hash": p_hash,
                        "args_hash": p_hash,
                        "args_preview": {"disallowed_tools": disallowed},
                        "execution_summary": reason[:240],
                        "batch_id": report.parked_batch_id,
                        "ttl_seconds": self._security_override_ttl_seconds,
                        "expires_at": expires_at,
                        "risk_level": "HIGH",
                        "reason": reason,
                        "policy_rules": ["sec_disallowed_tool"],
                        "security_block_id": "sec_disallowed_tool",
                        "data_mode": "metadata_only",
                    }
                    if self._execution_store is not None:
                        if hasattr(self._execution_store, "submit_approval_async"):
                            self._execution_store.submit_approval_async(ticket)
                        elif hasattr(self._execution_store, "submit_approval_sync"):
                            self._execution_store.submit_approval_sync(ticket)
                else:
                    report.status = ExecutionStatus.BLOCKED
                    report.outcome = ExecutionOutcome.POLICY_VIOLATION
                    report.block_kind = BlockKind.POLICY
                report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._emit_report(report)
                err = SecurityBlockError(reason)
                if ticket is not None:
                    setattr(err, "ticket", ticket)
                raise err
            report.add_timeline_event("Layer2", f"Shadow Alert: {reason}")

        # Output policy checks on accumulated text
        session = self._get_session()
        if full_text and not override_ok:
            out_pol = session.policy_snapshot.evaluate(
                report.context.agent_id, stage="output", text=full_text, nl_judge=self._nl_judge
            )
            if out_pol.decision == "BLOCK" and enforcement == "enforce":
                reason = out_pol.reason or "Blocked by output business policy"
                report.security.security_block = True
                report.security.block_reason = reason
                report.security.policy_violations.append(reason)
                report.governance.decision = "BLOCK"
                report.governance.policy_result = "VIOLATION"
                report.governance.authorization_result = "FAIL"
                report.status = ExecutionStatus.BLOCKED
                report.outcome = ExecutionOutcome.POLICY_VIOLATION
                report.block_kind = BlockKind.POLICY
                report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._emit_report(report)
                raise SecurityBlockError(reason)

            brain = _get_shared_microbrain()
            if brain is not None:
                try:
                    from ..brain.scanner import scan_output
                    from ..brain.schema import CONTENT_VIOLATIONS

                    mb_out = scan_output(full_text, brain=brain)
                    c_class = mb_out.get("content_class")
                    if mb_out.get("is_safe") is False or c_class in CONTENT_VIOLATIONS:
                        reason = mb_out.get("reason") or f"Blocked by output safety scan ({c_class or mb_out.get('injection_type', 'UNSAFE')})"
                        report.security.security_block = True
                        report.security.block_reason = reason
                        report.security.policy_violations.append(reason)
                        if enforcement == "enforce":
                            report.governance.decision = "BLOCK"
                            report.governance.policy_result = "VIOLATION"
                            report.governance.authorization_result = "FAIL"
                            report.status = ExecutionStatus.BLOCKED
                            report.outcome = ExecutionOutcome.SECURITY_BLOCK
                            report.block_kind = BlockKind.SECURITY
                            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                            self._emit_report(report)
                            raise SecurityBlockError(reason)
                        report.add_timeline_event("Layer2", f"Shadow Alert (Output): {reason}")
                except SecurityBlockError:
                    raise
                except Exception as exc:
                    logger.debug("MicroBrain output scan skipped: %s", exc)

        # Record budget usage
        session.budget.reserve_execution(session.session_id)
        session.budget.add_tokens(session.session_id, len(full_text) // 4)

        report.status = ExecutionStatus.SUCCESS
        report.outcome = ExecutionOutcome.SUCCESS
        report.governance.decision = "ALLOW"
        report.governance.policy_result = "PASS"
        report.governance.authorization_result = "PASS"
        report.metrics.performance.layer2_latency_ms = round(
            report.metrics.performance.layer2_latency_ms + (time.perf_counter() - l2_post_start) * 1000.0,
            2,
        )
        report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self._emit_report(report)

    def _emit_report(self, report: ExecutionReport) -> None:
        report.compute_governance_score()
        report.compute_summary()
        if self._execution_store is None:
            return
        try:
            if hasattr(self._execution_store, "save_async"):
                self._execution_store.save_async(report)
            elif hasattr(self._execution_store, "save"):
                self._execution_store.save(report)
        except Exception as exc:
            logger.warning("Failed to emit WrappedLLM execution report: %s", exc)

    def invoke(
        self,
        input_data: Any,
        config: Optional[dict[str, Any]] = None,
        *,
        agent: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        eff_agent = self._resolve_call_agent(agent, config, kwargs)
        prompt = _extract_untrusted_prompt_text(input_data, kwargs)
        history_text = _extract_history_text(input_data, kwargs)
        call_tools = kwargs.pop("tools", None)
        override_receipt = kwargs.pop("override_receipt", None)
        report, filtered_tools, allowed_set, enforcement, t0 = self._prepare_call(
            prompt, call_tools, agent_id=eff_agent, override_receipt=override_receipt, history_text=history_text
        )
        
        # Handle bound_tools filtering
        if self._bound_tools is not None:
            # Filter bound_tools down to allowed_set
            filtered_bound_tools = [t for t in self._bound_tools if _extract_tool_name(t) in allowed_set]
            if filtered_bound_tools and hasattr(self._llm, "bind_tools"):
                target = self._llm.bind_tools(filtered_bound_tools, **self._bind_kwargs)
            else:
                target = self._get_bound_target(filtered_tools, tuple(sorted(allowed_set)))
        else:
            target = self._get_bound_target(filtered_tools, tuple(sorted(allowed_set)))
        
        # Handle kwargs["tools"] (OpenAI style) - filter down to allowed_set
        if "tools" in kwargs and kwargs["tools"] is not None:
            kwargs["tools"] = [t for t in kwargs["tools"] if _extract_tool_name(t) in allowed_set]
        
        p_start = time.perf_counter()
        try:
            resp = target.invoke(input_data, config=config, **kwargs) if config is not None else target.invoke(input_data, **kwargs)
        except Exception as exc:
            report.metrics.performance.planner_latency_ms = round((time.perf_counter() - p_start) * 1000.0, 2)
            report.status = ExecutionStatus.FAILED
            report.outcome = ExecutionOutcome.FAILED
            report.error.type = type(exc).__name__
            report.error.failure_reason = str(exc)
            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit_report(report)
            raise
        report.metrics.performance.planner_latency_ms = round((time.perf_counter() - p_start) * 1000.0, 2)
        return self._finalize_response(
            resp, report, allowed_set, enforcement, t0, override_receipt=override_receipt
        )

    async def ainvoke(
        self,
        input_data: Any,
        config: Optional[dict[str, Any]] = None,
        *,
        agent: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        eff_agent = self._resolve_call_agent(agent, config, kwargs)
        prompt = _extract_untrusted_prompt_text(input_data, kwargs)
        history_text = _extract_history_text(input_data, kwargs)
        call_tools = kwargs.pop("tools", None)
        override_receipt = kwargs.pop("override_receipt", None)
        report, filtered_tools, allowed_set, enforcement, t0 = self._prepare_call(
            prompt, call_tools, agent_id=eff_agent, override_receipt=override_receipt, history_text=history_text
        )
        
        if self._bound_tools is not None:
            filtered_bound_tools = [t for t in self._bound_tools if _extract_tool_name(t) in allowed_set]
            if filtered_bound_tools and hasattr(self._llm, "bind_tools"):
                target = self._llm.bind_tools(filtered_bound_tools, **self._bind_kwargs)
            else:
                target = self._get_bound_target(filtered_tools, tuple(sorted(allowed_set)))
        else:
            target = self._get_bound_target(filtered_tools, tuple(sorted(allowed_set)))
        
        if "tools" in kwargs and kwargs["tools"] is not None:
            kwargs["tools"] = [t for t in kwargs["tools"] if _extract_tool_name(t) in allowed_set]
        
        p_start = time.perf_counter()
        try:
            resp = await (target.ainvoke(input_data, config=config, **kwargs) if config is not None else target.ainvoke(input_data, **kwargs))
        except Exception as exc:
            report.metrics.performance.planner_latency_ms = round((time.perf_counter() - p_start) * 1000.0, 2)
            report.status = ExecutionStatus.FAILED
            report.outcome = ExecutionOutcome.FAILED
            report.error.type = type(exc).__name__
            report.error.failure_reason = str(exc)
            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit_report(report)
            raise
        report.metrics.performance.planner_latency_ms = round((time.perf_counter() - p_start) * 1000.0, 2)
        return self._finalize_response(
            resp, report, allowed_set, enforcement, t0, override_receipt=override_receipt
        )

    def stream(
        self,
        input_data: Any,
        config: Optional[dict[str, Any]] = None,
        *,
        agent: Optional[str] = None,
        **kwargs: Any,
    ) -> Iterator[Any]:
        """Stream response with all pre-call checks and post-stream validation."""
        eff_agent = self._resolve_call_agent(agent, config, kwargs)
        prompt = _extract_untrusted_prompt_text(input_data, kwargs)
        history_text = _extract_history_text(input_data, kwargs)
        call_tools = kwargs.pop("tools", None)
        override_receipt = kwargs.pop("override_receipt", None)
        report, filtered_tools, allowed_set, enforcement, t0 = self._prepare_call(
            prompt, call_tools, agent_id=eff_agent, override_receipt=override_receipt, history_text=history_text
        )
        
        if self._bound_tools is not None:
            filtered_bound_tools = [t for t in self._bound_tools if _extract_tool_name(t) in allowed_set]
            if filtered_bound_tools and hasattr(self._llm, "bind_tools"):
                target = self._llm.bind_tools(filtered_bound_tools, **self._bind_kwargs)
            else:
                target = self._get_bound_target(filtered_tools, tuple(sorted(allowed_set)))
        else:
            target = self._get_bound_target(filtered_tools, tuple(sorted(allowed_set)))
        
        if "tools" in kwargs and kwargs["tools"] is not None:
            kwargs["tools"] = [t for t in kwargs["tools"] if _extract_tool_name(t) in allowed_set]
        
        try:
            stream_iter = target.stream(input_data, config=config, **kwargs) if config is not None else target.stream(input_data, **kwargs)
        except Exception as exc:
            report.status = ExecutionStatus.FAILED
            report.outcome = ExecutionOutcome.FAILED
            report.error.type = type(exc).__name__
            report.error.failure_reason = str(exc)
            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit_report(report)
            raise
        
        return _StreamProxy(self, stream_iter, report, allowed_set, enforcement, t0, override_receipt)

    def astream(
        self,
        input_data: Any,
        config: Optional[dict[str, Any]] = None,
        *,
        agent: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        """Async stream response with all pre-call checks and post-stream validation."""
        eff_agent = self._resolve_call_agent(agent, config, kwargs)
        prompt = _extract_untrusted_prompt_text(input_data, kwargs)
        history_text = _extract_history_text(input_data, kwargs)
        call_tools = kwargs.pop("tools", None)
        override_receipt = kwargs.pop("override_receipt", None)
        report, filtered_tools, allowed_set, enforcement, t0 = self._prepare_call(
            prompt, call_tools, agent_id=eff_agent, override_receipt=override_receipt, history_text=history_text
        )
        
        if self._bound_tools is not None:
            filtered_bound_tools = [t for t in self._bound_tools if _extract_tool_name(t) in allowed_set]
            if filtered_bound_tools and hasattr(self._llm, "bind_tools"):
                target = self._llm.bind_tools(filtered_bound_tools, **self._bind_kwargs)
            else:
                target = self._get_bound_target(filtered_tools, tuple(sorted(allowed_set)))
        else:
            target = self._get_bound_target(filtered_tools, tuple(sorted(allowed_set)))
        
        if "tools" in kwargs and kwargs["tools"] is not None:
            kwargs["tools"] = [t for t in kwargs["tools"] if _extract_tool_name(t) in allowed_set]
        
        try:
            stream_iter = target.astream(input_data, config=config, **kwargs) if config is not None else target.astream(input_data, **kwargs)
        except Exception as exc:
            report.status = ExecutionStatus.FAILED
            report.outcome = ExecutionOutcome.FAILED
            report.error.type = type(exc).__name__
            report.error.failure_reason = str(exc)
            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit_report(report)
            raise
        
        return _AsyncStreamProxy(self, stream_iter, report, allowed_set, enforcement, t0, override_receipt)

    def _call_openai_sync(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        eff_agent = self._resolve_call_agent(None, None, kwargs)
        prompt = _extract_untrusted_prompt_text(None, kwargs)
        history_text = _extract_history_text(None, kwargs)
        call_tools = kwargs.pop("tools", None)
        override_receipt = kwargs.pop("override_receipt", None)
        report, filtered_tools, allowed_set, enforcement, t0 = self._prepare_call(
            prompt, call_tools, agent_id=eff_agent, override_receipt=override_receipt, history_text=history_text
        )
        if filtered_tools:
            kwargs["tools"] = filtered_tools
        p_start = time.perf_counter()
        try:
            resp = fn(*args, **kwargs)
        except Exception as exc:
            report.metrics.performance.planner_latency_ms = round((time.perf_counter() - p_start) * 1000.0, 2)
            report.status = ExecutionStatus.FAILED
            report.outcome = ExecutionOutcome.FAILED
            report.error.type = type(exc).__name__
            report.error.failure_reason = str(exc)
            report.metrics.performance.total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit_report(report)
            raise
        report.metrics.performance.planner_latency_ms = round((time.perf_counter() - p_start) * 1000.0, 2)
        return self._finalize_response(
            resp, report, allowed_set, enforcement, t0, override_receipt=override_receipt
        )
