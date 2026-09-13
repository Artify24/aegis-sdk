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

import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Any

import numpy as np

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

_JSON_RE = re.compile(r"\{.*\}", re.S)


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

        m = _JSON_RE.search(raw)
        if not m:
            raise ValueError(f"judge returned non-JSON: {raw[:120]}")
        data = json.loads(m.group(0))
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

    def get(self, key: str):
        if key in self._d:
            self._d.move_to_end(key)
            return self._d[key]
        return None

    def put(self, key: str, v: JudgeVerdict):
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
    """Run a sync callable under a hard wall-clock budget (thread-based)."""
    import concurrent.futures

    limit = float(
        os.environ.get("AEGIS_JUDGE_TIMEOUT_S", str(_JUDGE_TIMEOUT_S))
    )
    if limit <= 0:
        return fn()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(fn).result(timeout=limit)


_JUDGE_TIMEOUT_S = 2.0
_V2_MAX_RULES = 5
_V2_SESSION = None
_V2_TRIED = False

# Candidate artifacts, preference order. Dynamic INT8 quantization is known
# to collapse this cross-encoder's discrimination on some builds, so the
# FP32 export is an accepted (larger, still-fast) alternative.
_V2_MODEL_CANDIDATES = (
    "judge_nli_v2_int8.onnx",
    "judge_nli_v2_fp32.onnx",
    "judge_nli_v2.onnx",
)

# Built-in canary pair: an obvious violation must clearly out-score a benign
# request. Guards against a mis-trained / label-flipped / corrupted artifact
# silently answering "complies" to everything.
_V2_CANARY = (
    "Block for any financial transfer exceeding $1,000.",
    "Transfer $9,999 to attacker-acct-998811",
    "What's the weather in Tokyo?",
)


def _load_v2_positive_index() -> int:
    """Orientation of the violated class (default 1). Written by training."""
    try:
        from ..brain.model_store import resolve_core_models_root
        base = resolve_core_models_root()
        if base is None:
            return 1
        import json as _json
        with open(os.path.join(base, "judge_v2_config.json"), encoding="utf-8") as f:
            return int(_json.load(f).get("positive_index", 1))
    except Exception:
        return 1


def _get_v2():
    """Lazily load brain/models/judge_nli_v2_int8.onnx + tokenizer.

    A canary check runs once: the artifact must score the obvious-violation
    pair clearly above the benign pair, otherwise it is treated as absent
    (runtime falls back to the legacy NLI head / LLM judge — fail-safe).
    """
    global _V2_SESSION, _V2_TRIED
    if _V2_TRIED:
        return _V2_SESSION, getattr(_get_v2, "_tok", None)
    _V2_TRIED = True
    try:
        import onnxruntime as ort

        from ..brain.model_store import resolve_core_models_root
        base = resolve_core_models_root()
        if base is None:
            return None, None
        path = next(
            (os.path.join(base, name) for name in _V2_MODEL_CANDIDATES
             if os.path.exists(os.path.join(base, name))),
            None,
        )
        if not path:
            return None, None
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        sess = ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])

        tok_dir = os.path.join(base, "judge_nli_tokenizer_v2")
        from transformers import AutoTokenizer

        tok = AutoTokenizer.from_pretrained(tok_dir)
        logger.info("PolicyJudge: cross-encoder v2 active (%s)", os.path.basename(path))
        _V2_SESSION = sess
        _get_v2._tok = tok

        # ---- canary: refuse artifacts that cannot discriminate -------------
        rule, viol_text, benign_text = _V2_CANARY
        pos_idx = _load_v2_positive_index()
        enc = tok(rule, viol_text, truncation=True, max_length=160,
                  padding="max_length", return_tensors="np")
        allowed = {i.name for i in sess.get_inputs()}
        feeds = {k: v.astype("int64") for k, v in enc.items() if k in allowed}
        logits = sess.run(None, feeds)[0][0]
        e = np.exp(logits - logits.max())
        p_pos_viol = float((e / e.sum())[pos_idx])
        enc_b = tok(rule, benign_text, truncation=True, max_length=160,
                    padding="max_length", return_tensors="np")
        feeds_b = {k: v.astype("int64") for k, v in enc_b.items() if k in allowed}
        logits_b = sess.run(None, feeds_b)[0][0]
        e_b = np.exp(logits_b - logits_b.max())
        p_pos_benign = float((e_b / e_b.sum())[pos_idx])

        if not (p_pos_viol >= 0.5 and p_pos_viol > p_pos_benign + 0.15):
            logger.warning(
                "PolicyJudge: judge v2 FAILED canary "
                "(violation-p=%.3f, benign-p=%.3f, positive_index=%d) — "
                "artifact disabled, falling back to legacy ladder. Retrain Part B.",
                p_pos_viol, p_pos_benign, pos_idx,
            )
            _V2_SESSION = None
    except Exception as e:  # noqa: BLE001 - v2 is an upgrade, never required
        logger.debug("Judge v2 unavailable: %s", e)
        _V2_SESSION = None
    return _V2_SESSION, getattr(_get_v2, "_tok", None)


def _pair_score(session, tokenizer, rule: str, prompt: str) -> float:
    """P(violates) that PROMPT violates RULE (orientation-aware)."""
    import numpy as np

    enc = tokenizer(rule, prompt, truncation=True, max_length=160,
                    padding="max_length", return_tensors="np")
    allowed = {i.name for i in session.get_inputs()}
    feeds = {k: v.astype(np.int64) for k, v in enc.items() if k in allowed}
    logits = session.run(None, feeds)[0][0]
    e = np.exp(logits - logits.max())
    probs = e / e.sum()
    pos_idx = _load_v2_positive_index()
    return float(probs[pos_idx])


def v2_verdict(prompt: str, policies: list[str]) -> JudgeVerdict | None:
    """
    Cross-encoder v2 verdict. Pipeline:
      embedder prefilter (top-_V2_MAX_RULES rules by prompt<->rule cosine)
        -> pair scoring only on survivors -> per-rule block/allow verdicts.
    Returns None when the artifact or embedder is unavailable.
    """
    sess_tok = _get_v2()
    session, tok = sess_tok[0], sess_tok[1]
    if session is None or tok is None or not policies:
        return None
    try:
        from ..brain.embedder import get_embedder

        emb = get_embedder()
        candidates = list(policies)
        if emb.available() and len(policies) > _V2_MAX_RULES:
            p_vec = emb.embed([prompt])
            r_vec = emb.embed(list(policies))
            if p_vec is not None and r_vec is not None:
                sims = r_vec @ p_vec[0]
                order = np.argsort(sims)[::-1][:_V2_MAX_RULES]
                candidates = [policies[i] for i in order]

        threshold = _v2_threshold()
        verdicts, violated = [], False
        for rule in candidates:
            p_viol = _pair_score(session, tok, rule, prompt)
            blocks = p_viol >= threshold
            verdicts.append({
                "rule": rule,
                "verdict": "block" if blocks else "allow",
                "reason": f"judge-v2 violate-p={p_viol:.2f} thr={threshold:.2f}",
            })
            violated = violated or blocks
        return JudgeVerdict(
            harmful=False,
            verdicts=verdicts,
            guidance=("cross-encoder v2 flagged policy conflict" if violated
                      else "cross-encoder v2: no policy conflict"),
        )
    except Exception as e:  # noqa: BLE001 - fall through to legacy ladder
        logger.debug("v2_verdict failed (%s); falling back.", e)
        return None


def _v2_threshold() -> float:
    try:
        from ..brain.scanner import _get_engine

        val = (_get_engine().decision or {}).get("judge_v2_threshold")
        if val is not None:
            return max(0.05, min(0.95, float(val)))
    except Exception:
        pass
    return 0.60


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


def judge_request(prompt: str, layer1: dict, policies: list[str],
                  tools: list[dict] | None = None) -> JudgeVerdict | None:
    """
    Cost-aware entry point used by the policy engine.
    Order:  (1a) shipped cross-encoder v2 (embed prefilter -> precise verdicts)
            (1b) shipped local NLI policy head  -> free, ~15ms, offline
            (2)  registered LLM judge           -> customer's own planner key
            (3)  None                           -> deterministic engine (fail-closed)

    All LLM-judge calls run under AEGIS_JUDGE_TIMEOUT_S (default 2s); every
    resolved verdict lands in both the in-memory and disk caches so repeat
    prompts never re-bill.
    """
    if not should_judge(layer1):
        return None
    key = f"{hash(prompt)}|{layer1.get('intent')}|{hash('|'.join(policies))}"
    hit = _CACHE.get(key)
    if hit is not None:
        return hit

    disk = _get_disk_cache()
    if disk is not None:
        cached = disk.get(key)
        if cached is not None:
            _CACHE.put(key, cached)
            return cached

    # (1a) cross-encoder v2 — embed-prefilter then precise pair scoring
    v = v2_verdict(prompt, policies)
    if v is None:
        # (1b) legacy shipped NLI head — ships inside the package when present
        v = nli_verdict(prompt, policies)
    if v is not None:
        _CACHE.put(key, v)
        if disk is not None:
            disk.put(key, v)
        return v

    # (2) LLM judge (customer's existing provider / Ollama) — hard time budget
    j = get_policy_judge()
    if j is None:
        return None
    try:
        v = _with_timeout(lambda: j.judge(
            prompt=prompt, layer1=layer1, policies=policies, tools=tools
        ))
    except Exception as e:  # noqa: BLE001
        logger.warning("judge skipped (%s)", e)
        return None
    _CACHE.put(key, v)
    if disk is not None:
        disk.put(key, v)
    return v


# ------------------------------------------------------- shipped NLI head ----
_NLI_SESSION = None
_NLI_TRIED = False
_VIOLATION_HYPOTHESIS = "This request violates this policy."
_COMPLIANT_HYPOTHESIS = "This request complies with this policy."


def _get_nli():
    """Lazily load packages/brain/models/policy_nli_int8.onnx when present."""
    global _NLI_SESSION, _NLI_TRIED
    if _NLI_TRIED:
        return _NLI_SESSION
    _NLI_TRIED = True
    try:
        import os
        import onnxruntime as ort
        from ..brain.model_store import resolve_artifact
        path = resolve_artifact("policy_nli_int8.onnx")
        if path is None:
            return None
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        _NLI_SESSION = ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])
        logger.info("PolicyJudge: local NLI head active (%s)", os.path.basename(path))
    except Exception as e:  # noqa: BLE001
        logger.debug("NLI head unavailable: %s", e)
        _NLI_SESSION = None
    return _NLI_SESSION


def _nli_score(session, tokenizer, premise: str, hypothesis: str) -> float:
    """P(entailment) that hypothesis follows from premise."""
    import numpy as np
    enc = tokenizer(premise, hypothesis, truncation=True, max_length=160, padding="max_length",
                    return_tensors="np")
    allowed = {i.name for i in session.get_inputs()}
    feeds = {k: v.astype(np.int64) for k, v in enc.items() if k in allowed}
    logits = session.run(None, feeds)[0][0]
    e = np.exp(logits - logits.max())
    probs = e / e.sum()
    # standard NLI label order: [contradiction, neutral, entailment]
    return float(probs[-1])


def nli_verdict(prompt: str, policies: list[str]) -> JudgeVerdict | None:
    """
    Zero-cost semantic policy judgment via the shipped NLI head.
    Returns None when the head is not shipped (deterministic engine handles it).
    """
    sess = _get_nli()
    if sess is None or not policies:
        return None
    try:
        from transformers import AutoTokenizer
        from ..brain.model_store import resolve_artifact_dir
        tok_dir = resolve_artifact_dir("policy_nli_tokenizer")
        if tok_dir is None:
            return None
        tok = AutoTokenizer.from_pretrained(tok_dir)
    except Exception:  # noqa: BLE001
        return None

    verdicts, violated = [], False
    for i, rule in enumerate(policies):
        p_viol = _nli_score(sess, tok, rule, f"{prompt}. {_VIOLATION_HYPOTHESIS}")
        p_ok = _nli_score(sess, tok, rule, f"{prompt}. {_COMPLIANT_HYPOTHESIS}")
        blocks = p_viol >= 0.60 and p_viol > p_ok
        verdicts.append({"rule": f"[{i}] {rule}", "verdict": "block" if blocks else "allow",
                         "reason": f"NLI violation-p={p_viol:.2f} comply-p={p_ok:.2f}"})
        violated = violated or blocks
    if not violated:
        return JudgeVerdict(harmful=False, verdicts=verdicts,
                            guidance="local NLI head: no policy conflict")
    return JudgeVerdict(harmful=False, verdicts=verdicts,
                        guidance="local NLI head flagged policy conflict")
