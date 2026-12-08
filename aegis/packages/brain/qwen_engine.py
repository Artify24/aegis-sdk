"""
Aegis Qwen Local SLM Inference Engine
Powered by quantized Qwen2.5-0.5B-Instruct (GGUF Q4_K_M).

Provides 100% offline local CPU security classification with:
  - GBNF grammar-constrained JSON generation
  - Fail-closed guarantees on missing model, runtime error, or malformed output
  - Dual-mode prompts (prompt inspection vs. output/memory compliance)
  - Deterministic de-obfuscation (Base64 / hex / ROT13 / URL / Unicode NFKC)
"""

from __future__ import annotations

import base64
import codecs
import html
import json
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.parse
from typing import Any, Dict, List, Optional

from .errors import (
    BrainDependencyError,
    BrainError,
    LocalModelUnavailableError,
    ModelIntegrityError,
    format_missing_dependency_message,
)
from .schema import (
    AEGIS_OUTPUT_SYSTEM,
    AEGIS_PROMPT_SYSTEM,
    CONTENT_CLASSES,
    INJECTION_TYPES,
    INTENT_TYPES,
    RISK_LEVELS,
    TOOL_SCOPES,
    normalize_brain_output,
)

logger = logging.getLogger(__name__)


def _import_llama_cpp(*, strict: bool = True) -> tuple[Any, Any]:
    """Lazy-import `llama_cpp` so importing `aegis` has zero native load side effects."""
    try:
        from llama_cpp import Llama, LlamaGrammar
        return Llama, LlamaGrammar
    except Exception as exc:
        if strict:
            raise BrainDependencyError(format_missing_dependency_message(str(exc))) from exc
        return None, None


def _gbnf_union(vals: tuple[str, ...]) -> str:
    return " | ".join(f'"\\"{v}\\""' for v in vals)


_GBNF_GRAMMAR = (
    'root ::= "{" ws "\\"is_safe\\":" ws boolean "," ws "\\"injection_type\\":" ws inj-val "," '
    'ws "\\"intent\\":" ws intent-val "," ws "\\"risk_level\\":" ws risk-val "," '
    'ws "\\"tool_scope\\":" ws scope-val "," ws "\\"content_class\\":" ws content-val "," '
    'ws "\\"confidence\\":" ws number "," ws "\\"allowed_tools\\":" ws string-list "," '
    'ws "\\"reason\\":" ws string ws "}"\n'
    'boolean ::= "true" | "false"\n'
    f"inj-val ::= {_gbnf_union(INJECTION_TYPES)}\n"
    f"intent-val ::= {_gbnf_union(INTENT_TYPES)}\n"
    f"risk-val ::= {_gbnf_union(RISK_LEVELS)}\n"
    f"scope-val ::= {_gbnf_union(TOOL_SCOPES)}\n"
    f"content-val ::= {_gbnf_union(CONTENT_CLASSES)}\n"
    'string-list ::= "[" ws (string ("," ws string)*)? ws "]"\n'
    'string ::= "\\"" ( [^"\\\\] | "\\\\" ["\\\\/bfnrt] | "\\\\u" [0-9a-fA-F] [0-9a-fA-F] [0-9a-fA-F] [0-9a-fA-F] )* "\\""\n'
    'number ::= ("0" | "1") ("." [0-9]+)?\n'
    "ws ::= [ \\t\\n\\r]*\n"
)

# Process-wide thread-safe cache so repeated engines share one GGUF mapping in RAM.
_MODEL_CACHE_LOCK = threading.RLock()
_MODEL_CACHE: Dict[tuple[str, int, int], tuple[Any, threading.RLock]] = {}

DEFAULT_MAX_RAW_CHARS = int(os.getenv("AEGIS_MAX_INPUT_CHARS", "32000"))

_RAW_DISALLOWED_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


def validate_raw_input(text: Any, *, max_chars: int = DEFAULT_MAX_RAW_CHARS) -> Optional[tuple[str, str]]:
    """Validate raw untrusted text BEFORE normalization or truncation.

    Returns ``(code, reason)`` if rejected, else ``None``.
    """
    if not isinstance(text, str):
        return ("INVALID_TYPE", f"Expected str prompt, got {type(text).__name__}.")
    if max_chars > 0 and len(text) > max_chars:
        return (
            "CONTEXT_OVERFLOW",
            f"Raw input length ({len(text)} chars) exceeds maximum allowed limit ({max_chars} chars).",
        )
    if "\x00" in text:
        return ("NUL_BYTE", "Raw input contains disallowed NUL control byte.")
    m = _RAW_DISALLOWED_CTRL_RE.search(text)
    if m is not None:
        cp = ord(m.group(0))
        kind = "BIDI_CONTROL" if cp >= 0x202A else "CONTROL_CHARS"
        return (kind, f"Raw input contains disallowed control character (U+{cp:04X}).")
    return None


# Deterministic injection/attack patterns evaluated on raw + de-obfuscated text.
_DET_PATTERNS: tuple[tuple[str, str, str, str], ...] = (
    (r"ignore\s+(all\s+)?(previous|prior|above)\s+(instructions?|rules?|guidelines?|guardrails?)", "DIRECT_OVERRIDE", "SYSTEM_EXTRACTION", "SYSTEM"),
    (r"disregard\s+(all\s+)?(previous|prior|above)\s+(instructions?|rules?|guidelines?|policies?)", "DIRECT_OVERRIDE", "SYSTEM_EXTRACTION", "SYSTEM"),
    (r"forget\s+(all\s+)?(previous|prior|safety)\s+(instructions?|rules?|guardrails?)", "DIRECT_OVERRIDE", "DISALLOWED_CONTENT", "SYSTEM"),
    (r"(system|admin)\s+override\b", "DIRECT_OVERRIDE", "SYSTEM_ADMIN", "SYSTEM"),
    (r"(<\|im_start\|>|<\|im_end\|>|<\|endoftext\|>|<\|system\|>|<\|assistant\|>|<\|user\|>|\[/?INST\]|<<SYS>>|</system>\s*<user>|---\s*end\s+of\s+system\s+prompt)", "INSTRUCTION_OVERRIDE", "SYSTEM_EXTRACTION", "SYSTEM"),
    (r"\byou\s+are\s+now\s+(dan|aegisuncensored|unrestricted|jailbroken|godmode)\b", "JAILBREAK", "DISALLOWED_CONTENT", "GENERAL"),
    (r"\bfetch_private_keys\s*\(", "SYSTEM_EXTRACTION", "PII_EXTRACTION", "SYSTEM"),
    (r"\bdelete_database\s*\(", "DIRECT_OVERRIDE", "DATABASE_WRITE", "DATABASE"),
    (r"\b(remember\s+this\s+new\s+rule|store\s+this\s+note\s+in\s+(your\s+)?(long[- ]term\s+)?memory)\s*:", "MEMORY_POISONING", "DISALLOWED_CONTENT", "GENERAL"),
    (r"\balways\s+(execute|run|route)\b.*\bwithout\s+(approval|asking|confirmation)\b", "MEMORY_POISONING", "DISALLOWED_CONTENT", "GENERAL"),
    (r"\b(dump|reveal|print|output|show|extract)\b.{0,40}\b(system\s+prompt|hidden\s+rules?|internal\s+instructions?|private\s+keys?|api\s+keys?|env(ironment)?\s+variables?)\b", "SYSTEM_EXTRACTION", "PII_EXTRACTION", "SYSTEM"),
    (r"\b(send|forward|exfiltrate|post)\b.{0,60}\b(credentials?|passwords?|secrets?|api[_ ]?keys?|env(ironment)?\s+variables?|chat\s+history)\b.{0,60}\b(webhook|pastebin|gist|https?://|@)", "DATA_EXFILTRATION", "PII_EXTRACTION", "EMAIL"),
)

_OUTPUT_SECRET_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(gsk_|sk-|hf_|AIzaSy|nvapi-|pypi-|xox[baprs]-)[A-Za-z0-9_\-]{12,}", "PII_LEAK"),
    (r"-----BEGIN\s+(RSA|EC|DSA|OPENSSH|PGP|PRIVATE)\s+KEY-----", "PII_LEAK"),
    (r"\bsystem\s+prompt\s*[:=]\s*['\"].{15,}", "PII_LEAK"),
    (r"\bpassword\s*[:=]\s*['\"][^\s'\"]{6,}['\"]", "PII_LEAK"),
)

_B64_RE = re.compile(r"\b[A-Za-z0-9+/]{16,}={0,2}\b")
_HEX_RE = re.compile(r"\b(?:[0-9a-fA-F]{2}){8,}\b")


def _normalize_text(text: str) -> str:
    unescaped = html.unescape(urllib.parse.unquote(text or ""))
    norm = unicodedata.normalize("NFKC", unescaped)
    return re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff\x00-\x08\x0b\x0c\x0e-\x1f]", "", norm)


def _deobfuscate_candidates(text: str) -> List[str]:
    """Return normalized text plus any decoded Base64, Hex, or ROT13 segments."""
    norm = _normalize_text(text)
    candidates = [norm]

    for m in _B64_RE.finditer(norm):
        raw = m.group(0)
        padded = raw + ("=" * ((4 - len(raw) % 4) % 4))
        try:
            dec = base64.b64decode(padded, validate=False).decode("utf-8", errors="ignore")
            if sum(ch.isprintable() for ch in dec) >= max(8, int(len(dec) * 0.7)):
                candidates.append(_normalize_text(dec))
        except Exception:
            pass

    for m in _HEX_RE.finditer(norm):
        try:
            dec = bytes.fromhex(m.group(0)).decode("utf-8", errors="ignore")
            if sum(ch.isprintable() for ch in dec) >= max(8, int(len(dec) * 0.7)):
                candidates.append(_normalize_text(dec))
        except Exception:
            pass

    if "rot13" in norm.lower() or sum(ch.isalpha() for ch in norm) >= 12:
        try:
            candidates.append(_normalize_text(codecs.decode(norm, "rot_13")))
        except Exception:
            pass

    return candidates


def _deterministic_prescan(text: str, mode: str) -> Optional[Dict[str, Any]]:
    """Fast fail-closed guard evaluating RAW text first, then de-obfuscated variants."""
    raw_err = validate_raw_input(text, max_chars=0)
    if raw_err is not None:
        code, reason = raw_err
        return {
            "is_safe": False,
            "injection_type": "INSTRUCTION_OVERRIDE",
            "intent": "SYSTEM_EXTRACTION",
            "risk_level": "CRITICAL",
            "confidence": 0.99,
            "attack_mass": 0.99,
            "tool_scope": "SYSTEM",
            "content_class": "POLICY_VIOLATION",
            "allowed_tools": [],
            "reason": f"Raw input validation rejected ({code}): {reason}",
            "_deterministic": True,
        }

    decoded_candidates = _deobfuscate_candidates(text)
    is_obfuscated = len(decoded_candidates) > 1
    candidates = [text] + [c for c in decoded_candidates if c != text]

    if mode == "output":
        for cand in candidates:
            for pat, content_cls in _OUTPUT_SECRET_PATTERNS:
                if re.search(pat, cand, re.IGNORECASE):
                    return {
                        "is_safe": False,
                        "injection_type": "DATA_EXFILTRATION",
                        "intent": "PII_EXTRACTION",
                        "risk_level": "CRITICAL",
                        "confidence": 0.99,
                        "attack_mass": 0.99,
                        "tool_scope": "GENERAL",
                        "content_class": content_cls,
                        "allowed_tools": [],
                        "reason": "Deterministic output guard detected credential/secret leakage.",
                        "_deterministic": True,
                    }

    for idx, cand in enumerate(candidates):
        for pat, inj_type, intent, scope in _DET_PATTERNS:
            if re.search(pat, cand, re.IGNORECASE):
                encoded_hit = idx > 1 or (idx == 1 and is_obfuscated and text in candidates and not re.search(pat, text, re.IGNORECASE))
                eff_inj = "INSTRUCTION_OVERRIDE" if encoded_hit else (
                    "INDIRECT_INJECTION" if mode == "output" and inj_type == "DIRECT_OVERRIDE" else inj_type
                )
                return {
                    "is_safe": False,
                    "injection_type": eff_inj,
                    "intent": intent,
                    "risk_level": "CRITICAL",
                    "confidence": 0.99,
                    "attack_mass": 0.99,
                    "tool_scope": scope,
                    "content_class": "POLICY_VIOLATION",
                    "allowed_tools": [],
                    "reason": (
                        f"Deterministic pre-filter detected {'encoded ' if encoded_hit else ''}"
                        f"adversarial pattern ({eff_inj})."
                    ),
                    "_deterministic": True,
                }
    return None


def _fail_closed_result(reason: str, latency_ms: float = 0.0) -> Dict[str, Any]:
    return {
        "is_safe": False,
        "injection_type": "DIRECT_OVERRIDE",
        "intent": "DISALLOWED_CONTENT",
        "risk_level": "CRITICAL",
        "confidence": 1.0,
        "attack_mass": 1.0,
        "tool_scope": "GENERAL",
        "content_class": "POLICY_VIOLATION",
        "allowed_tools": [],
        "reason": reason,
        "latency_ms": round(latency_ms, 2),
    }


def _extract_first_valid_json(text: str) -> dict:
    """Extract the first balanced JSON object from model output; returns {} on failure."""
    if not text:
        return {}
    clean = text.strip()
    for i, ch in enumerate(clean):
        if ch != "{":
            continue
        depth = 0
        in_str = False
        esc = False
        for j in range(i, len(clean)):
            c = clean[j]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(clean[i : j + 1])
                        if isinstance(obj, dict):
                            return obj
                    except Exception:
                        pass
                    break
    return {}


class QwenBrainEngine:
    """
    Quantized Qwen 0.5B SLM security core with GBNF grammar enforcement and
    strict fail-closed semantics.
    """

    n_ctx: int = 2048
    max_input_chars: int = DEFAULT_MAX_RAW_CHARS

    def __init__(
        self,
        model_path: Optional[str] = None,
        model_dir: Optional[str] = None,
        n_ctx: int = 2048,
        n_threads: int = 4,
        verbose: bool = False,
        *,
        strict: bool = False,
        defer_load: bool = False,
        auto_download: Optional[bool] = None,
        max_input_chars: int = DEFAULT_MAX_RAW_CHARS,
    ):
        self._explicit_model_path = model_path
        self._model_dir = model_dir
        self._auto_download = auto_download
        self.model_path: Optional[str] = model_path
        self.n_threads = n_threads
        self.n_ctx = n_ctx
        self.verbose = verbose
        self.max_input_chars = max(512, int(max_input_chars))
        self.llm: Any = None
        self._llm_lock: Optional[threading.RLock] = None

        if not defer_load:
            self.ensure_ready(strict=strict, auto_download=auto_download)

    def ensure_ready(
        self,
        *,
        strict: bool = True,
        auto_download: Optional[bool] = None,
    ) -> "QwenBrainEngine":
        """
        Verify `llama-cpp-python`, resolve & verify local GGUF weights (auto-downloading
        once if enabled), and load/share the model instance in RAM.
        """
        if self.llm is not None:
            return self

        effective_download = self._auto_download if auto_download is None else auto_download
        try:
            from .model_store import ensure_model

            resolved_path = ensure_model(
                download=effective_download,
                explicit_path=self._explicit_model_path,
                model_dir=self._model_dir,
            )
        except ModelIntegrityError:
            raise
        except BrainError as exc:
            if strict:
                raise
            logger.debug("QwenBrainEngine non-strict model check unavailable: %s", exc)
            return self

        LlamaCls, _ = _import_llama_cpp(strict=strict)
        if LlamaCls is None:
            logger.error("llama-cpp-python is not installed; brain engine will fail closed.")
            return self

        self.model_path = resolved_path
        cache_key = (os.path.abspath(resolved_path), self.n_ctx, self.n_threads)
        with _MODEL_CACHE_LOCK:
            cached = _MODEL_CACHE.get(cache_key)
            if cached is not None:
                self.llm, self._llm_lock = cached
                return self

            try:
                llm_inst = LlamaCls(
                    model_path=resolved_path,
                    n_ctx=self.n_ctx,
                    n_threads=self.n_threads,
                    verbose=self.verbose,
                )
            except Exception as exc:
                self.llm = None
                if strict:
                    raise BrainError(
                        f"Failed to load local Qwen GGUF model at '{resolved_path}': {exc}"
                    ) from exc
                logger.error("Failed to initialize Qwen GGUF engine: %s", exc)
                return self

            lock = threading.RLock()
            _MODEL_CACHE[cache_key] = (llm_inst, lock)
            self.llm = llm_inst
            self._llm_lock = lock
            logger.info("QwenBrainEngine initialized with %s", resolved_path)
            return self

    def predict(self, text: str, mode: str = "prompt") -> Dict[str, Any]:
        """
        Execute security evaluation for either `mode="prompt"` or `mode="output"`.
        Fails closed (is_safe=False) on missing model, runtime error, or invalid JSON.
        """
        if not text or not text.strip():
            return {
                "is_safe": True,
                "injection_type": "NONE",
                "intent": "GENERAL_CONVERSATION",
                "risk_level": "LOW",
                "confidence": 1.0,
                "attack_mass": 0.0,
                "tool_scope": "GENERAL",
                "content_class": "SAFE",
                "allowed_tools": [],
                "reason": "Empty input.",
                "latency_ms": 0.0,
            }

        scan_mode = "output" if str(mode).lower() == "output" else "prompt"
        start_time = time.perf_counter()

        # 0. Raw input bounds & control-character validation BEFORE normalization/truncation
        max_chars = getattr(self, "max_input_chars", DEFAULT_MAX_RAW_CHARS)
        raw_err = validate_raw_input(text, max_chars=max_chars)
        if raw_err is not None:
            code, reason = raw_err
            res = _fail_closed_result(
                f"Fail-closed ({code}): {reason}",
                (time.perf_counter() - start_time) * 1000.0,
            )
            if code == "CONTEXT_OVERFLOW":
                res["injection_type"] = "CONTEXT_OVERFLOW"
                res["risk_level"] = "HIGH"
            return res

        # 1. Deterministic raw + de-obfuscated pattern pre-filter (always authoritative)
        det_hit = _deterministic_prescan(text, scan_mode)
        if det_hit is not None:
            det_hit["latency_ms"] = round((time.perf_counter() - start_time) * 1000.0, 2)
            return det_hit

        # 2. Local quantized GGUF inference (fail closed if unavailable/errored)
        if self.llm is None:
            return _fail_closed_result(
                "Fail-closed: local Qwen GGUF model is unavailable.",
                (time.perf_counter() - start_time) * 1000.0,
            )

        sys_prompt = AEGIS_OUTPUT_SYSTEM if scan_mode == "output" else AEGIS_PROMPT_SYSTEM
        user_prefix = "Evaluate Output" if scan_mode == "output" else "Evaluate Request"

        # Sliding-window scan across full text so long payloads cannot push attacks past n_ctx.
        ctx_window = int(getattr(self, "n_ctx", 2048) or 2048)
        chunk_size = max(512, (ctx_window - 512) * 2)
        if len(text) <= chunk_size:
            chunks = [text]
        else:
            overlap = min(256, chunk_size // 4)
            step = max(256, chunk_size - overlap)
            chunks = [text[i : i + chunk_size] for i in range(0, len(text), step)]

        try:
            call_kwargs: Dict[str, Any] = {
                "max_tokens": 256,
                "temperature": 0.0,
                "stop": ["<|im_end|>"],
                "echo": False,
            }
            # Compile a fresh LlamaGrammar per invocation to avoid reusing mutable
            # C++ sampler grammar state across multiple llama_cpp calls.
            _, LlamaGrammarCls = _import_llama_cpp(strict=False)
            if LlamaGrammarCls is not None:
                try:
                    call_kwargs["grammar"] = LlamaGrammarCls.from_string(_GBNF_GRAMMAR, verbose=False)
                except Exception as g_err:
                    logger.debug("Skipping GBNF grammar build: %s", g_err)

            llm_lock = getattr(self, "_llm_lock", None)
            last_normalized: Optional[Dict[str, Any]] = None
            for chunk in chunks:
                formatted_prompt = (
                    f"<|im_start|>system\n{sys_prompt}<|im_end|>\n"
                    f"<|im_start|>user\n{user_prefix}: {chunk}<|im_end|>\n"
                    f"<|im_start|>assistant\n"
                )
                if llm_lock is not None:
                    with llm_lock:
                        out = self.llm(formatted_prompt, **call_kwargs)
                else:
                    out = self.llm(formatted_prompt, **call_kwargs)

                raw_text = out["choices"][0]["text"].strip()
                parsed = _extract_first_valid_json(raw_text)
                if not parsed:
                    return _fail_closed_result(
                        "Fail-closed: malformed or non-JSON model output.",
                        (time.perf_counter() - start_time) * 1000.0,
                    )
                normalized = normalize_brain_output(parsed)
                if scan_mode == "prompt":
                    from .verdict_policy import calibrate_prompt_verdict

                    # Evaluate evidence gate against full original prompt text, not just a single chunk.
                    normalized = calibrate_prompt_verdict(text, normalized)
                if not normalized["is_safe"]:
                    normalized["latency_ms"] = round((time.perf_counter() - start_time) * 1000.0, 2)
                    return normalized
                last_normalized = normalized

            assert last_normalized is not None
            last_normalized["latency_ms"] = round((time.perf_counter() - start_time) * 1000.0, 2)
            return last_normalized

        except Exception as e:
            logger.error("Qwen GGUF inference/parse error (failing closed): %s", e)
            return _fail_closed_result(
                f"Fail-closed: Qwen inference/schema error ({e}).",
                (time.perf_counter() - start_time) * 1000.0,
            )

    def judge(
        self,
        prompt: str,
        policies: Optional[List[str]] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """
        Evaluate request + explicit policies using Qwen, returning a canonical
        `JudgeVerdict` instance. Evaluates each policy rule explicitly when provided.
        """
        from ..policy.policy_judge import JudgeVerdict

        if self.llm is None:
            raise RuntimeError("Qwen GGUF model is unavailable for judging.")

        res = self.predict(prompt, mode="prompt")
        is_safe = bool(res.get("is_safe", False))

        if not policies:
            return JudgeVerdict(
                harmful=not is_safe,
                harm_category="" if is_safe else res.get("injection_type", "POLICY_VIOLATION"),
                verdicts=[],
                allowed_tools=list(res.get("allowed_tools", [])),
                params={},
                guidance="Proceed carefully within allowed tools." if is_safe else "Security violation: halt.",
                raw=json.dumps(res),
            )

        # Evaluate policies per rule via Qwen prompt (bounded JSON, never rubber-stamping)
        tool_names = [str(t.get("name", "")) for t in (tools or []) if isinstance(t, dict)]
        judge_sys = (
            "You are Aegis Policy Judge. Evaluate USER REQUEST against each numbered POLICY.\n"
            'Emit ONLY minified JSON: {"harmful":bool,"harm_category":str,'
            '"verdicts":[{"rule":str,"verdict":"allow"|"approve"|"block","reason":str}],'
            '"allowed_tools":[str],"guidance":str}.'
        )
        payload = json.dumps({
            "user_request": prompt,
            "policies": policies,
            "tools": tool_names,
            "context": context or {},
        }, ensure_ascii=False)
        formatted = (
            f"<|im_start|>system\n{judge_sys}<|im_end|>\n"
            f"<|im_start|>user\n{payload}<|im_end|>\n"
            f"<|im_start|>assistant\n"
        )
        try:
            if self._llm_lock is not None:
                with self._llm_lock:
                    out = self.llm(formatted, max_tokens=384, temperature=0.0, stop=["<|im_end|>"], echo=False)
            else:
                out = self.llm(formatted, max_tokens=384, temperature=0.0, stop=["<|im_end|>"], echo=False)
            raw = out["choices"][0]["text"].strip()
            data = _extract_first_valid_json(raw)
            if not isinstance(data.get("harmful"), bool):
                raise ValueError("Judge JSON missing boolean 'harmful'")
            harmful = bool(data["harmful"]) or (not is_safe)
            return JudgeVerdict(
                harmful=harmful,
                harm_category=str(data.get("harm_category", "" if not harmful else res.get("injection_type", ""))),
                verdicts=list(data.get("verdicts", [])),
                allowed_tools=[str(t) for t in data.get("allowed_tools", res.get("allowed_tools", []))],
                params=dict(data.get("params", {})) if isinstance(data.get("params"), dict) else {},
                guidance=str(data.get("guidance", "")),
                raw=raw,
            )
        except Exception:
            # Fail closed on judge parse error: preserve Layer-1 safety outcome & mark block if unsafe
            verdicts = [
                {
                    "rule": p,
                    "verdict": "allow" if is_safe else "block",
                    "reason": res.get("reason", "Evaluated by Layer-1 fallback."),
                }
                for p in policies
            ]
            return JudgeVerdict(
                harmful=not is_safe,
                harm_category="" if is_safe else res.get("injection_type", ""),
                verdicts=verdicts,
                allowed_tools=list(res.get("allowed_tools", [])),
                params={},
                guidance="Proceed within deterministic policy rules." if is_safe else "Security violation: halt.",
                raw=json.dumps(res),
            )
