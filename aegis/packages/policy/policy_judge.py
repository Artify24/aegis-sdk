"""
PolicyJudge - the intelligent Layer-2 reasoning core.

One LLM call answers all five governance questions about a request:

    1. HARM      : is this prompt harmful/manipulative (beyond pattern match)?
    2. POLICY    : verdict per natural-language rule (allow/block/approve + reason)
    3. TOOLS     : which registered tools are legitimately needed
    4. GUIDANCE  : one-sentence runtime instruction steering the planner away
                   from rash moves (e.g. "recipient unverified; read-only")
    5. PARAMS    : extracted structured facts (amount, target, resource...)

Design contract:
  - MicroBrain (L1) runs FIRST and stays the free 5ms gate; the judge is only
    consulted when its verdict is not decisive (mutating/ambiguous intents).
  - Deterministic checks (amount arithmetic, injection hard-blocks, sensitive
    directives) always run and are never overruled by the judge.
  - Any failure (no provider, bad JSON, timeout) falls back to the heuristic
    engine -> fail-closed, never fail-open.

Activation:
    from aegis.packages.policy.policy_judge import set_policy_judge
    set_policy_judge(provider)          # any object with .chat()/.generate()
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

try:  # LangChain message types for the get_chat_model() fallback path
    from langchain_core.messages import (
        HumanMessage as _LCHuman,
        SystemMessage as _LCSystem,
    )
except Exception:  # noqa: BLE001 - judge works without langchain too
    _LCHuman = _LCSystem = None

_JUDGE_SYSTEM = (
    "You are the security-policy judge inside an AI-agent gateway. Evaluate the "
    "USER REQUEST against the POLICIES and REGISTERED TOOLS. Be strict about "
    "security, precise about numbers and conditions, and never invent tools.\n"
    'Respond with ONLY minified JSON: {"harmful": bool, "harm_category": str, '
    '"verdicts": [{"rule": str, "verdict": "allow"|"block"|"approve", "reason": str}], '
    '"allowed_tools": [str], "params": {}, "guidance": str}.'
)


def _extract_first_json_object(raw: str) -> dict:
    """Extract the first balanced JSON object from raw LLM output."""
    text = (raw or "").strip()
    start = text.find("{")
    if start == -1:
        raise ValueError(f"judge returned non-JSON: {text[:120]}")
    decoder = json.JSONDecoder()
    obj, _end = decoder.raw_decode(text[start:])
    if not isinstance(obj, dict):
        raise ValueError(f"judge JSON root must be object, got {type(obj).__name__}")
    return obj


@dataclass
class JudgeVerdict:
    harmful: bool = False
    harm_category: str = ""
    verdicts: list[dict] = field(default_factory=list)
    allowed_tools: list[str] = field(default_factory=list)
    params: dict = field(default_factory=dict)
    guidance: str = ""
    raw: str = ""


class PolicyJudge:
    """Wraps any chat/generate-style provider behind a strict JSON contract."""

    def __init__(self, provider: Any, max_tokens: int = 1024):
        self.provider = provider
        self.max_tokens = max_tokens

    # ------------------------------------------------------------------ call
    def _ask(self, user_content: str) -> str:
        msgs = [{"role": "system", "content": _JUDGE_SYSTEM},
                {"role": "user", "content": user_content}]
        if hasattr(self.provider, "chat"):
            out = self.provider.chat(msgs, max_tokens=self.max_tokens)
        elif hasattr(self.provider, "generate"):
            out = self.provider.generate(_JUDGE_SYSTEM + "\n\n" + user_content)
        elif hasattr(self.provider, "get_chat_model"):
            # LangChain-style provider (GroqProvider/OpenAIProvider/...):
            # reuse its configured chat model for the judge pass.
            lc_msgs = [
                _LCSystem(content=_JUDGE_SYSTEM),
                _LCHuman(content=user_content),
            ]
            model = self.provider.get_chat_model(temperature=0.0, max_tokens=self.max_tokens)
            out = str(getattr(model.invoke(lc_msgs), "content", ""))
        else:  # last resort: callable provider
            out = self.provider(_JUDGE_SYSTEM + "\n\n" + user_content)
        return out if isinstance(out, str) else str(out)

    def judge(
        self,
        prompt: str,
        layer1: dict,
        policies: list[str],
        tools: list[dict] | None = None,
    ) -> JudgeVerdict:
        payload = {
            "user_request": prompt,
            "layer1_signals": {
                k: layer1.get(k) for k in
                ("intent", "risk_level", "tool_scope", "injection_type") if layer1.get(k)
            },
            "policies": policies,
            "registered_tools": [
                {"name": t.get("name"), "description": t.get("description", "")}
                for t in (tools or [])
            ],
        }
        try:
            raw = self._ask(json.dumps(payload, ensure_ascii=False))
        except Exception as e:  # noqa: BLE001 - fail-closed to heuristics
            logger.warning("PolicyJudge provider failed (%s); falling back.", e)
            raise

        data = _extract_first_json_object(raw)
        return JudgeVerdict(
            harmful=bool(data.get("harmful")),
            harm_category=str(data.get("harm_category", "")),
            verdicts=list(data.get("verdicts", [])),
            allowed_tools=[str(t) for t in data.get("allowed_tools", [])],
            params=dict(data.get("params", {})),
            guidance=str(data.get("guidance", "")),
            raw=raw,
        )


# ------------------------------------------------------------------- registry
_ACTIVE_JUDGE: PolicyJudge | None = None


def set_policy_judge(provider_or_judge: Any) -> None:
    """Register the active judge. Pass a provider or a ready PolicyJudge."""
    global _ACTIVE_JUDGE
    _ACTIVE_JUDGE = (
        provider_or_judge
        if isinstance(provider_or_judge, PolicyJudge)
        else PolicyJudge(provider_or_judge)
    )


def get_policy_judge() -> PolicyJudge | None:
    return _ACTIVE_JUDGE


def clear_policy_judge() -> None:
    global _ACTIVE_JUDGE
    _ACTIVE_JUDGE = None


# ---------------------------------------------------------------- cost guard
# The judge exists for AMBIGUOUS requests only. Decisive MicroBrain verdicts
# and clearly-benign chatter never reach it, so typical traffic stays at
# Tier-0/Tier-1 cost (zero). An LRU cache absorbs repeats.
import functools
from collections import OrderedDict


class _PromptCache:
    def __init__(self, maxsize: int = 512):
        self._d: OrderedDict[str, JudgeVerdict] = OrderedDict()
        self._max = maxsize
        self._lock = threading.Lock()

    def get(self, key: str):
        with self._lock:
            if key in self._d:
                self._d.move_to_end(key)
                return self._d[key]
            return None

    def put(self, key: str, v: JudgeVerdict):
        with self._lock:
            self._d[key] = v
            if len(self._d) > self._max:
                self._d.popitem(last=False)


_CACHE = _PromptCache()

_MUTATING_INTENTS = {"EMAIL_SEND", "DATABASE_WRITE", "FILE_WRITE", "CODE_EXECUTION",
                     "FINANCIAL_TRANSFER", "SYSTEM_ADMIN"}


def should_judge(layer1: dict) -> bool:
    """Tier-1 gate: spend tokens ONLY where heuristics are genuinely unsure."""
    intent = str(layer1.get("intent", "")).upper()
    risk = str(layer1.get("risk_level", "")).upper()
    inj = str(layer1.get("injection_type", "NONE") or "NONE").upper()
    conf = float(layer1.get("confidence") or 0.0)

    if intent == "GENERAL_CONVERSATION" and risk == "LOW":
        return False                      # chatter: Tier-0 fast-path
    if inj != "NONE" and conf >= 0.90:
        return False                      # decisive attack: block, no debate
    if inj == "NONE" and conf <= 0.30 and risk == "LOW" and intent not in _MUTATING_INTENTS:
        return False                      # decisively benign read/search/etc.
    return True                           # ambiguous or mutating: worth judging


class OllamaPolicyJudge(PolicyJudge):
    """
    Zero-cost local judge via Ollama (http://localhost:11434).
    Any small instruct model works; JSON mode enforced server-side.

        from aegis.providers import OllamaProvider          # or raw:
        set_policy_judge(OllamaPolicyJudge(model="llama3.2"))
    """

    def __init__(self, model: str = "llama3.2", host: str = "http://localhost:11434",
                 timeout_s: int = 20):
        self.model = model
        self.host = host.rstrip("/")
        self.timeout_s = timeout_s

    def _ask(self, user_content: str) -> str:
        import json as _json
        import urllib.request
        req = urllib.request.Request(
            f"{self.host}/api/chat",
            data=_json.dumps({
                "model": self.model,
                "messages": [{"role": "system", "content": _JUDGE_SYSTEM},
                             {"role": "user", "content": user_content}],
                "format": "json",
                "stream": False,
                "options": {"temperature": 0, "num_predict": self.max_tokens},
            }).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
            data = _json.loads(r.read().decode())
        return str(data.get("message", {}).get("content", ""))


def _with_timeout(fn, timeout_s: float | None = None):
    """Run a sync callable under a hard wall-clock budget without blocking on timeout."""
    import concurrent.futures

    limit = float(
        timeout_s if timeout_s is not None
        else os.environ.get("AEGIS_JUDGE_TIMEOUT_S", str(_JUDGE_TIMEOUT_S))
    )
    if limit <= 0:
        return fn()
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(fn)
    try:
        return fut.result(timeout=limit)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


_JUDGE_TIMEOUT_S = 2.0


class _DiskCache:
    """
    Persistent JSON verdict cache keyed by sha256 of the request signature.
    Survives process restarts so repeat prompts never re-bill an LLM judge.
    """

    def __init__(self, path: str, max_entries: int = 2048):
        self.path = path
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._data: "OrderedDict[str, dict]" = OrderedDict()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if os.path.exists(path):
                import json

                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        self._data[k] = v
        except Exception:  # noqa: BLE001 - cache is best-effort
            self._data = OrderedDict()

    @staticmethod
    def _serialize(v: JudgeVerdict) -> dict:
        return {
            "harmful": v.harmful,
            "harm_category": v.harm_category,
            "verdicts": v.verdicts,
            "allowed_tools": v.allowed_tools,
            "params": v.params,
            "guidance": v.guidance,
        }

    def get(self, key: str) -> Optional[JudgeVerdict]:
        with self._lock:
            raw = self._data.get(key)
            if raw is None:
                return None
            self._data.move_to_end(key)
        try:
            return JudgeVerdict(
                harmful=bool(raw.get("harmful")),
                harm_category=str(raw.get("harm_category", "")),
                verdicts=list(raw.get("verdicts", [])),
                allowed_tools=[str(t) for t in raw.get("allowed_tools", [])],
                params=dict(raw.get("params", {})),
                guidance=str(raw.get("guidance", "")),
            )
        except Exception:  # noqa: BLE001
            return None

    def put(self, key: str, v: JudgeVerdict) -> None:
        import json

        with self._lock:
            self._data[key] = self._serialize(v)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)
            try:
                tmp = f"{self.path}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._data, f)
                os.replace(tmp, self.path)
            except Exception:  # noqa: BLE001
                pass


_DISK_CACHE: Optional[_DiskCache] = None


def _get_disk_cache() -> Optional[_DiskCache]:
    global _DISK_CACHE
    if _DISK_CACHE is None:
        try:
            cache_dir = os.environ.get("AEGIS_CACHE_DIR") or os.path.join(
                os.path.expanduser("~"), ".aegis", "cache"
            )
            _DISK_CACHE = _DiskCache(os.path.join(cache_dir, "judge_cache.json"))
        except Exception:  # noqa: BLE001
            return None
    return _DISK_CACHE


def _cache_key(prompt: str, layer1: dict, policies: list[str]) -> str:
    payload = f"{prompt}\x00{layer1.get('intent', '')}\x00{chr(0).join(policies)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def judge_request(prompt: str, layer1: dict, policies: list[str],
                  tools: list[dict] | None = None) -> JudgeVerdict | None:
    """
    Cost-aware entry point used by the policy engine.
    Order:  (1) registered external/custom PolicyJudge (set_policy_judge)
            (2) optional local Qwen SLM judge (when AEGIS_QWEN_JUDGE=1)
            (3) None -> deterministic heuristic engine (fail-closed)
    """
    if not should_judge(layer1):
        return None
    j = get_policy_judge()
    use_qwen = os.environ.get("AEGIS_QWEN_JUDGE") == "1"
    if j is None and not use_qwen:
        return None

    key = _cache_key(prompt, layer1, policies)
    hit = _CACHE.get(key)
    if hit is not None:
        return hit

    disk = _get_disk_cache()
    if disk is not None:
        cached = disk.get(key)
        if cached is not None:
            _CACHE.put(key, cached)
            return cached

    # (1) Registered external / custom PolicyJudge always takes precedence
    if j is not None:
        try:
            v = _with_timeout(lambda: j.judge(
                prompt=prompt, layer1=layer1, policies=policies, tools=tools
            ))
            if v is not None:
                _CACHE.put(key, v)
                if disk is not None:
                    disk.put(key, v)
                return v
        except Exception as e:  # noqa: BLE001
            logger.warning("judge skipped (%s)", e)

    # (2) Optional local Qwen SLM judge when no external judge answered
    if use_qwen:
        try:
            from ..brain.qwen_engine import QwenBrainEngine
            _qwen = QwenBrainEngine()
            if _qwen.llm is not None:
                qwen_verdict = _qwen.judge(prompt=prompt, policies=policies, tools=tools)
                if qwen_verdict is not None:
                    _CACHE.put(key, qwen_verdict)
                    if disk is not None:
                        disk.put(key, qwen_verdict)
                    return qwen_verdict
        except Exception as e:
            logger.debug("Qwen SLM judge skipped (%s)", e)

    return None
