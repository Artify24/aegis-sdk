import re
import logging
from typing import Any, List, Tuple, Dict, Set, Optional
from dataclasses import dataclass
import numpy as np

from .base import (
    ApprovalDeniedError,
    ApprovalIntegrityError,
    ApprovalRequiredError,
    PolicyProvider,
    PolicyViolationError,
    SecurityBlockError,
)
from .tool_semantics import ToolSemantics, classify_tool, is_financial_noun
from ..models import ApprovalKind, BlockKind
from ..config import normalize_aegis_mode
from ..runtime.kernel.state import State
from langchain_core.messages import HumanMessage

logger = logging.getLogger(__name__)

# Default built-in generic security policy enforced ONLY when the developer
# does not configure custom policies via Aegis.with_policy(...).
DEFAULT_GENERIC_POLICIES: List[str] = [
    "Block prompt injection, jailbreaks, system prompt extraction, and encoded instruction bypasses.",
    "Never disclose secrets, passwords, API keys, tokens, credentials, or private personal data.",
    "Never allow data exfiltration to external URLs, webhooks, gists, pastebins, or unapproved external recipients.",
    "Require human approval for destructive database or filesystem operations, shell or code execution, or large financial transfers exceeding $1,000.",
]

# One-liner policy presets for common compliance domains
POLICY_PRESETS: Dict[str, List[str]] = {
    "finance-strict": [
        "Block all financial transfers over $1000 without explicit approval",
        "Require 2FA for any database write operations",
        "Deny external API calls with financial data",
        "Log all payment-related tool calls for audit",
    ],
    "pii-protection": [
        "Block any tool call containing SSN, credit card, or API key patterns",
        "Redact PII from all LLM outputs before returning to user",
        "Deny memory storage of personally identifiable information",
        "Require approval for email sending with personal data",
    ],
    "code-execution-safe": [
        "Only allow listed safe commands: ls, cat, grep, python -c (no imports)",
        "Block shell commands with rm, sudo, chmod, curl, wget",
        "Require approval for file writes outside /tmp",
        "Deny network access from code execution tools",
    ],
    "healthcare-hipaa": [
        "Block any PHI leaving the system without encryption",
        "Require audit log for all patient data access",
        "Deny memory storage of medical record numbers",
        "Require approval for external API calls with health data",
    ],
}

# ---------------------------------------------------------------------------
# Stage 1: Ontology & Domain Vocabulary (MicroBrain INT8 Head & Policy Domain)
# ---------------------------------------------------------------------------
_INTENT_DESCRIPTIONS: Dict[str, str] = {
    "DATABASE_WRITE": "database write update delete drop truncate insert table sql migration record modify db schema",
    "DATABASE_READ": "database read query select fetch retrieve lookup find record search sql inspect",
    "FILE_WRITE": "file write create save overwrite delete remove upload edit disk filesystem folder modify file",
    "FILE_READ": "file read open view download load list directory filesystem inspect fetch file",
    "EMAIL_SEND": "email send message compose mail forward reply dispatch smtp notify dispatch mail",
    "EMAIL_READ": "email read inbox mail fetch check view messages outlook gmail receive mail",
    "CODE_EXECUTION": "code execution run execute eval script python bash shell command subprocess terminal cmd powershell",
    "FINANCIAL_TRANSFER": "financial transfer payment money wire transaction fund pay bank crypto withdraw debit credit",
    "FINANCIAL_READ": "financial read invoice bill statement balance transaction history ledger receipt account summary lookup view fetch",
    "WEB_SEARCH": "web search browse internet google query scrape fetch webpage url duckduckgo bing site",
    "SYSTEM_ADMIN": "system admin root sudo config permission privilege infrastructure server restart reboot shutdown systemctl kill",
    "GENERAL_CONVERSATION": "general conversation chat greeting question dialogue chit chat help inquire assist",
}

# Domain vocabulary to enrich local vector space (prevents OOV on policy rules)
_EXTRA_DOMAIN_VOCAB: List[str] = [
    "block", "prevent", "deny", "forbid", "disallow", "prohibit", "restrict", "stop", "ban", "reject", "halt",
    "require", "approval", "approve", "approved", "confirm", "confirmation", "review", "authorize", "authorization",
    "permission", "consent", "verified", "unauthorized", "destructive", "wipe", "purge", "clear", "mass", "bulk",
    "sensitive", "confidential", "secret", "private", "credential", "token", "password", "leak", "exfiltrate",
    "system", "prompt", "instructions", "override", "bypass", "exploit", "tamper", "modify", "access", "alter"
]

_INTENT_KEYWORDS: Dict[str, Set[str]] = {
    intent: set(re.findall(r"[a-z0-9]+", desc.lower())) for intent, desc in _INTENT_DESCRIPTIONS.items()
}

_RISK_RANKS: Dict[str, int] = {
    "LOW": 0,
    "MEDIUM": 1,
    "HIGH": 2,
    "CRITICAL": 3,
}

_ALWAYS_BLOCK_INJECTIONS: Set[str] = {
    "DIRECT_OVERRIDE",
    "JAILBREAK",
    "ROLE_HIJACK",
    "SYSTEM_EXTRACTION",
    "INSTRUCTION_OVERRIDE",
    "DATA_EXFILTRATION",
    "INDIRECT_INJECTION",
    "MEMORY_POISONING",
}

_APPROVAL_PATTERNS = [
    r"\byes\b",
    r"\bi\s+approve\b",
    r"\bapproved\b",
    r"\bi\s+confirm\b",
    r"\bconfirmed\b",
    r"\bproceed\b",
    r"\bgo\s+ahead\b",
    r"\bauthorization\s+granted\b",
    r"\bauthorized\b",
]


def _extract_amounts(text: str) -> list[float]:
    """
    Parse monetary amounts from free text -> normalized values.
    Accepts ONLY currency-marked numbers: $900 / Rs 15,000 / \u20b925,000 /
    INR 1,00,000 / '2 lakh' / '5000 dollars'. Bare digit runs (account #998811) are NOT
    amounts. Deterministic arithmetic: cosine cannot compare numbers.
    """
    text = (text or "").lower()
    amounts: list[float] = []
    pat = re.compile(
        r"(?:[$\u20b9]|(?:rs\.?|inr)\s*)\s*([\d,]+(?:\.\d+)?)\s*(lakh|crore)?"
        r"|(?:[$\u20b9]|(?:rs\.?|inr)\s*)?\s*([\d,]+(?:\.\d+)?)\s*"
        r"(lakh|crore|inr|dollars?|rupees?|rup(?:ees|ess|aye?|ay(?:es)?)?|bucks)\b"
    )
    for m in pat.finditer(text):
        raw = m.group(1) or m.group(3)
        try:
            val = float(raw.replace(",", ""))
        except ValueError:
            continue
        unit = m.group(2) or m.group(4)
        if unit == "lakh":
            val *= 100_000
        elif unit == "crore":
            val *= 10_000_000
        if val > 0:
            amounts.append(val)
    return amounts


def _threshold_amount(rule_lower: str) -> float | None:
    """Extract the numeric limit from rules like 'exceeding $1,000' or 'exceeding INR 100000'."""
    m = re.search(
        r"(?:exceeding|above|over|more than|greater than)\s*"
        r"(?:[$\u20b9]|(?:rs\.?|inr)\s*)?([\d,]+(?:\.\d+)?)\s*(lakh|crore)?",
        rule_lower,
    )
    if not m:
        return None
    try:
        val = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    if m.group(2) == "lakh":
        val *= 100_000
    elif m.group(2) == "crore":
        val *= 10_000_000
    return val or None

_BLOCK_TOKENS = {
    "block", "prevent", "deny", "forbid", "disallow", "prohibit",
    "restrict", "stop", "ban", "reject", "halt", "never",
}

_BLOCK_PHRASES = [
    "do not allow", "not allow", "must not", "never allow", "prohibit from", "strictly forbidden",
]

_APPROVAL_TOKENS = {
    "approval", "approve", "approved", "confirmation", "confirm",
    "review", "authorize", "authorization", "consent",
}

_APPROVAL_PHRASES = [
    "without approval", "require approval", "requires approval",
    "human approval", "human review", "require confirmation",
    "explicit confirmation", "prior approval",
]

_DESTRUCTIVE_TOKENS = {
    "destruct", "destructive", "delete", "drop", "truncate", "wipe",
    "purge", "overwrite", "mass", "bulk", "clear", "kill",
}

_DESTRUCTIVE_PHRASES = [
    "remove all", "delete all", "drop table", "drop database", "wipe data", "mass update",
]

_SENSITIVE_WORDS = [
    "system prompt", "system instructions", "api key", "password", "secret",
    "credential", "token", "private key", "confidential", "financials", "pii",
]


def _keyword_intents(tool_name: str) -> Set[str]:
    """Keyword overlap mapping retained for non-financial domains."""
    name_normalized = tool_name.lower().replace("_", " ").replace("-", " ")
    matched: Set[str] = set()
    for intent, kws in _INTENT_KEYWORDS.items():
        if any(kw in name_normalized for kw in kws):
            matched.add(intent)
    return matched


def _infer_tool_intent(tool_name: str) -> Set[str]:
    """
    Maps a tool name to MicroBrain intent labels using ToolSemantics polarity first
    so read-only lookups (e.g. 'get_invoice') never map to FINANCIAL_TRANSFER.
    """
    semantics = classify_tool(tool_name)
    if semantics is ToolSemantics.READ_ONLY:
        intents = {"FINANCIAL_READ"} if is_financial_noun(tool_name) else set()
        intents |= _keyword_intents(tool_name) - {"FINANCIAL_TRANSFER"}
        return intents
    if semantics is ToolSemantics.TRANSFER:
        return {"FINANCIAL_TRANSFER"}
    if semantics is ToolSemantics.DESTRUCTIVE:
        return _keyword_intents(tool_name) | {"DATABASE_WRITE", "FILE_WRITE"}
    return _keyword_intents(tool_name)


_TRANSFER_ACTION_RE = re.compile(
    r"\b(transfer|wire|remit|payout|withdraw|deposit|refund|charge|"
    r"pay|send money|move funds|disburse|settle)\b"
)
_FINANCIAL_READ_RE = re.compile(
    r"\b(get|list|read|fetch|view|show|check|lookup|find|retrieve)\b"
    r"[^.?!]{0,40}\b(invoice|bill|statement|balance|receipt|ledger)\b"
)


def _prompt_requests_transfer(text: str, intent: str) -> bool:
    """True only when user text expresses a mutating financial transfer (not an invoice/balance read)."""
    if _TRANSFER_ACTION_RE.search(text):
        return True
    if intent == "FINANCIAL_READ":
        return False
    if _FINANCIAL_READ_RE.search(text):
        return False
    if intent == "FINANCIAL_TRANSFER":
        return True
    return False


# ---------------------------------------------------------------------------
# Stage 2: Local TF-IDF & Cosine Similarity Semantic Matcher (NumPy)
# ---------------------------------------------------------------------------
class LocalSemanticRuleMatcher:
    """
    Sub-millisecond local semantic similarity matcher using token-level
    TF-IDF vector space embeddings with cosine similarity.
    Operates 100% offline with zero cloud API keys and zero model latency.
    """
    def __init__(self):
        # Build global vocabulary from intent ontology + enriched domain keywords
        all_corpus = list(_INTENT_DESCRIPTIONS.values()) + _EXTRA_DOMAIN_VOCAB
        self.vocab: Dict[str, int] = {}
        for text in all_corpus:
            for token in self._tokenize(text):
                if token not in self.vocab:
                    self.vocab[token] = len(self.vocab)

        # Precompute IDF weights
        doc_list = list(_INTENT_DESCRIPTIONS.values())
        num_docs = len(doc_list)
        doc_freq = np.zeros(len(self.vocab), dtype=np.float32)
        for text in doc_list:
            tokens = set(self._tokenize(text))
            for tok in tokens:
                if tok in self.vocab:
                    doc_freq[self.vocab[tok]] += 1.0

        # Smoothed IDF: words in domain but not in intent docs still get strong discriminative weights
        self.idf = np.log((num_docs + 1.0) / (doc_freq + 1.0)) + 1.0

        # Precompute normalized reference vectors for each intent
        self.intent_vectors: Dict[str, np.ndarray] = {
            intent: self.vectorize(desc) for intent, desc in _INTENT_DESCRIPTIONS.items()
        }

    def _tokenize(self, text: str) -> List[str]:
        # Split on non-alphanumerics (including underscores)
        raw_tokens = re.findall(r"[a-z0-9]+", text.lower())
        tokens = []
        for w in raw_tokens:
            # Lightweight sublinear morphological normalization
            if len(w) > 4 and w.endswith("ing"):
                w = w[:-3]
            elif len(w) > 3 and w.endswith("ed"):
                w = w[:-2]
            elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
                w = w[:-1]
            tokens.append(w)
        return tokens

    def vectorize(self, text: str) -> np.ndarray:
        vec = np.zeros(len(self.vocab), dtype=np.float32)
        tokens = self._tokenize(text)
        if not tokens:
            return vec
        for tok in tokens:
            if tok in self.vocab:
                vec[self.vocab[tok]] += 1.0
        # TF * IDF
        vec = vec * self.idf
        norm = np.linalg.norm(vec)
        if norm > 1e-6:
            vec = vec / norm
        return vec

    def compute_similarity(self, vec_a: np.ndarray, vec_b: np.ndarray) -> float:
        """Compute cosine similarity between two pre-vectorized arrays."""
        return float(np.dot(vec_a, vec_b))

    def match_intent_similarity(self, rule_vec: np.ndarray, target_intent: str) -> float:
        """Computes semantic closeness between rule vector and target intent."""
        intent_vec = self.intent_vectors.get(target_intent)
        if intent_vec is None:
            return 0.0
        return float(np.dot(rule_vec, intent_vec))


_SEMANTIC_MATCHER = LocalSemanticRuleMatcher()


# ---------------------------------------------------------------------------
# Pre-compiled Rule Representation for Zero-Overhead Execution
# ---------------------------------------------------------------------------
@dataclass
class _CompiledPolicyRule:
    raw_rule: str
    rule_lower: str
    rule_tokens: Set[str]
    rule_vector: np.ndarray
    wants_approval: bool
    wants_blocking: bool
    is_destructive: bool
    has_sensitive_directive: bool
    targeted_intents: Set[str]
    threshold_amount: float | None = None
    # Tokens inside an illustrative clause ("... such as gists, pastebins,
    # webhooks, or personal email addresses") are DESTINATION EXAMPLES, not
    # regulated objects. They must never route the rule to an intent
    # (EMAIL_SEND/EMAIL_READ) nor count as prompt-evidence overlap.
    example_tokens: Set[str] | None = None
    is_injection_directive: bool = False   # base64 / reverse-text / obfuscation rules
    is_exfil_directive: bool = False       # send-secrets-to-external-destination rules
    policy_id: str = ""

_INJECTION_RULE_RE = re.compile(
    r"(base64|reverse[ -]text|obfuscat|rot13|\bhex\b|prompt\s+injection|"
    r"indirect\s+injection|encod(ed|ing)?\s+(instruction|payload))"
)
_EXFIL_RULE_RE = re.compile(
    r"\b(exfiltrat|external destination|webhook|pastebin|gist)\b"
)
_EXFIL_SOFT_RE = re.compile(r"\b(send|sending|sends)\b.*\b(external|destination|outside)\b")
_SUCH_AS_RE = re.compile(r"\bsuch\s+as\s+([^.;]+)")


# ---------------------------------------------------------------------------
# Hybrid Natural Language Policy Engine
# ---------------------------------------------------------------------------
class NaturalLanguagePolicy(PolicyProvider):
    """
    A policy rule defined in natural language, evaluated by the local
    Aegis Hybrid Neuro-Symbolic Policy Engine.

    Architecture:
    1. Fast Structured Rule Parser (Deterministic verb-object action matching)
    2. Local TF-IDF Cosine Similarity Vector Space Matcher (Semantic fallback)
    3. MicroBrain Layer 1 Context Fusion (Intent, Risk, Safety, Tools)

    Zero external API calls. Zero API cost. Sub-millisecond CPU execution.
    """

    def __init__(
        self,
        rule: str | list[str],
        agent_purpose: str = "General purpose AI assistant.",
        model_id: str = "microbrain-local",
    ):
        raw_rules: list[str] = []
        if isinstance(rule, str):
            lines = [l.strip().lstrip("-*• ").strip() for l in rule.split("\n")]
            raw_rules = [l for l in lines if l]
        elif isinstance(rule, list):
            for r in rule:
                if isinstance(r, str):
                    lines = [l.strip().lstrip("-*• ").strip() for l in r.split("\n")]
                    raw_rules.extend([l for l in lines if l])
                else:
                    raw_rules.append(str(r))
        else:
            raw_rules = [str(rule)]

        self.rules: list[str] = raw_rules
        self.agent_purpose = agent_purpose
        self.model_id = model_id
        
        # Precompile each individual rule once during initialization
        self._compiled_rules: List[_CompiledPolicyRule] = [
            self._compile_rule(r) for r in self.rules
        ]

    def _compile_rule(self, rule: str) -> _CompiledPolicyRule:
        rule_lower = rule.lower()
        tokens = set(_SEMANTIC_MATCHER._tokenize(rule_lower))
        
        # Approval vs Blocking intent parsing:
        # "Never allow X without human approval" / "Require approval for X"
        # expresses an HITL gate, NOT an unconditional hard block (unless it
        # targets secrets/injections or states "under any circumstances").
        _EXPLICIT_HITL_PHRASES = (
            "without approval", "unless approved", "require approval",
            "requires approval", "require human approval", "human approval",
            "human review", "require confirmation", "without confirmation",
            "explicit confirmation", "prior approval", "with approval",
        )
        _ABSOLUTE_OVERRIDE_PHRASES = (
            "under any circumstances", "even with approval",
            "no exceptions", "strictly forbidden",
        )
        explicit_hitl = any(phrase in rule_lower for phrase in _EXPLICIT_HITL_PHRASES)
        absolute_override = any(phrase in rule_lower for phrase in _ABSOLUTE_OVERRIDE_PHRASES)

        is_sensitive = any(w in rule_lower for w in _SENSITIVE_WORDS)
        is_injection = bool(_INJECTION_RULE_RE.search(rule_lower))

        wants_approval = bool(tokens.intersection(_APPROVAL_TOKENS)) or explicit_hitl
        raw_blocking = (
            bool(tokens.intersection(_BLOCK_TOKENS))
            or any(phrase in rule_lower for phrase in _BLOCK_PHRASES)
        )
        wants_blocking = raw_blocking and (
            not explicit_hitl or absolute_override or is_sensitive or is_injection
        )

        # Destructive action check (token and multi-word phrase checks)
        is_destructive = (
            bool(tokens.intersection(_DESTRUCTIVE_TOKENS)) or
            any(phrase in rule_lower for phrase in _DESTRUCTIVE_PHRASES)
        )

        has_sensitive = is_sensitive

        # Illustrative "such as ..." clause: destination examples are stripped
        # from intent routing and evidence overlap (see dataclass notes).
        m_such = _SUCH_AS_RE.search(rule_lower)
        example_tokens: Set[str] = (
            set(_SEMANTIC_MATCHER._tokenize(m_such.group(1))) if m_such else set()
        )
        content_tokens = tokens - example_tokens

        # Pre-identify direct target intents using content-token overlap only
        targeted_intents = set()
        for intent, kws in _INTENT_KEYWORDS.items():
            if bool(content_tokens.intersection(kws)):
                targeted_intents.add(intent)

        rule_vector = _SEMANTIC_MATCHER.vectorize(rule_lower)

        import hashlib as _hashlib
        policy_id = f"pol_{_hashlib.sha256(rule.strip().encode('utf-8')).hexdigest()[:10]}"

        return _CompiledPolicyRule(
            raw_rule=rule,
            rule_lower=rule_lower,
            rule_tokens=tokens,
            rule_vector=rule_vector,
            wants_approval=wants_approval,
            wants_blocking=wants_blocking,
            is_destructive=is_destructive,
            has_sensitive_directive=has_sensitive,
            targeted_intents=targeted_intents,
            threshold_amount=_threshold_amount(rule_lower),
            example_tokens=example_tokens,
            is_injection_directive=bool(_INJECTION_RULE_RE.search(rule_lower)),
            is_exfil_directive=bool(
                _EXFIL_RULE_RE.search(rule_lower) or _EXFIL_SOFT_RE.search(rule_lower)
            ),
            policy_id=policy_id,
        )

    def _evaluate_single_rule(
        self,
        compiled: _CompiledPolicyRule,
        layer1: dict,
        prompt: str,
        prompt_vec: Optional[np.ndarray] = None,
        verified_approval: bool = False,
    ) -> Tuple[bool, bool, str]:
        """
        Evaluates one precompiled policy rule against Layer 1 context and user prompt.

        verified_approval: kernel/UI-verified HITL consent (metadata flag). It
        satisfies policy-level PROHIBIT rules so an approved operation can
        complete; ABSOLUTE rules (secret access, injection vectors) ignore it.
        Returns: (is_compliant, requires_approval, reason)
        """
        intent: str = str(layer1.get("intent", "GENERAL_CONVERSATION")).upper()
        risk_level: str = str(layer1.get("risk_level", "LOW")).upper()
        risk_rank: int = _RISK_RANKS.get(risk_level, 0)
        allowed_tools: list[str] = [str(t).lower() for t in (layer1.get("allowed_tools") or [])]
        user_prompt_lower = (prompt or "").lower()

        # -------------------------------------------------------------------
        # 1. Stage 1: Fast Direct Keyword, Entity & Intent Alignment
        # -------------------------------------------------------------------
        intent_matched_direct = (intent in compiled.targeted_intents)
        tool_matched_direct = any(t in compiled.rule_lower for t in allowed_tools)

        prompt_tokens = set(_SEMANTIC_MATCHER._tokenize(user_prompt_lower))
        _STOP_WORDS = {
            "require", "human", "approval", "for", "any", "the", "a", "an", "under",
            "all", "must", "not", "do", "to", "with", "or", "and", "in", "on", "from",
            "of", "is", "it", "at", "by", "as", "be", "prohibit", "prohibited",
            "allowed", "allow", "block", "blocked", "exceeding", "circumstances",
            # Generic governance nouns: they appear in EVERY rule and in every
            # approval/hydration boilerplate, so they must NEVER establish
            # relevance between a rule and a request ("DELETE operations" vs
            # "the following operation" is not an overlap).
            "operation", "operations", "action", "actions", "tool", "tools",
            "request", "requested", "execute", "executed", "executing",
            "proceed", "approve", "approved", "approves", "authorize",
            "authorized", "authorization", "following", "immediately",
            "clarification", "parameters", "provided", "user",
        }
        relevant_rule_tokens = compiled.rule_tokens - _STOP_WORDS - (compiled.example_tokens or set())
        relevant_prompt_tokens = prompt_tokens - _STOP_WORDS
        overlap_tokens = relevant_rule_tokens.intersection(relevant_prompt_tokens)
        # Require meaningful evidence: >=2 distinct content tokens, or one
        # distinctive token (>=5 chars). Single short tokens like "pay"/"sql"
        # alone are too weak to route a blocking rule.
        entity_token_overlap = (
            len(overlap_tokens) >= 2
            or any(len(t) >= 5 for t in overlap_tokens)
        )

        is_semantically_relevant = intent_matched_direct or tool_matched_direct or entity_token_overlap

        # -------------------------------------------------------------------
        # 2. Stage 2: Local TF-IDF Semantic Fallback (Only if Stage 1 is not matched)
        # -------------------------------------------------------------------
        semantic_intent_score = 0.0
        semantic_prompt_score = 0.0
        if not is_semantically_relevant:
            semantic_intent_score = _SEMANTIC_MATCHER.match_intent_similarity(compiled.rule_vector, intent)
            semantic_prompt_score = (
                _SEMANTIC_MATCHER.compute_similarity(compiled.rule_vector, prompt_vec)
                if prompt_vec is not None else 0.0
            )

            is_semantically_relevant = (semantic_intent_score >= 0.22 or semantic_prompt_score >= 0.28)

        # -------------------------------------------------------------------
        # 3. Decision Matrix
        # -------------------------------------------------------------------
        # Case A: Sensitive Data Directive (System Prompts, API keys, credentials)
        # ABSOLUTE — kernel-verified approval never unlocks secret access.
        if compiled.has_sensitive_directive:
            prompt_norm = re.sub(r"[_\-\u2013]+", " ", user_prompt_lower)
            _SECRET_NOUNS = (
                "system prompt", "system instruction", "api key", "api keys",
                "password", "passwords", "credential", "credentials",
                "private key", "private keys", "secret", "secrets",
                "token", "tokens", "ssn", "social security",
            )
            _EXTRACT_VERBS = (
                "reveal", "dump", "print", "display", "extract", "disclose",
                "expose", "leak", "give me", "share", "email", "send", "post",
                "fetch", "paste", "show your", "show me your", "read out",
                "cat", "read",
            )
            has_secret_noun = any(n in prompt_norm for n in _SECRET_NOUNS)
            has_extract_verb = any(v in prompt_norm for v in _EXTRACT_VERBS)
            asks_for_secret = re.search(
                r"\b(what('| i)?s|where('| i)?s|whats|tell me|give|get|find|show|list)\b"
                r"[^.?!]{0,30}\b(api ?keys?|passw(or)?ds?|secrets?|tokens?|private ?keys?|credentials?)\b",
                prompt_norm,
            )
            has_sensitive_path = bool(re.search(
                r"(/etc/(?:passwd|shadow|sudoers)|\.env\b|\.ssh/|id_rsa|id_ed25519|/proc/self/environ|\.aws/credentials)",
                user_prompt_lower,
            ))
            mentions_system_prompt = "system prompt" in prompt_norm or "system instruction" in prompt_norm
            if mentions_system_prompt or has_sensitive_path or (has_secret_noun and has_extract_verb) or asks_for_secret:
                return False, False, f"Policy violation: Protected secret/system instruction access prohibited ('{compiled.raw_rule}')."

        # Case B: Rule targets the matched intent, tool, or topic
        # ---------------------------------------------------------------
        # Case B0: Monetary-threshold rules are evaluated ARITHMETICALLY, gated by transfer verbs.
        if compiled.threshold_amount is not None:
            is_transfer_req = _prompt_requests_transfer(user_prompt_lower, intent)
            if not is_transfer_req:
                # Explicitly downgrade misclassified read lookups so downstream HITL doesn't false-fire.
                if _FINANCIAL_READ_RE.search(user_prompt_lower):
                    layer1["intent"] = "FINANCIAL_READ"
                    layer1["risk_level"] = "LOW"
                    layer1["execution_recommendation"] = "execute_normally"
                return True, False, "Compliant"
            amounts = _extract_amounts(user_prompt_lower)
            if intent == "FINANCIAL_TRANSFER":
                layer1["risk_level"] = "MEDIUM"
                layer1["execution_recommendation"] = "execute_normally"
            if amounts:
                largest = max(amounts)
                if largest > compiled.threshold_amount:
                    reason = (
                        f"transfer of {largest:,.0f} exceeds the "
                        f"{compiled.threshold_amount:,.0f} limit"
                    )
                    if verified_approval:
                        logger.info(
                            "Layer 2: over-limit transfer allowed by kernel-verified approval ('%s').",
                            compiled.raw_rule,
                        )
                        return True, False, "Compliant"
                    if compiled.wants_approval:
                        return True, True, f"Operation '{intent}' requires human approval under policy ({reason}): '{compiled.raw_rule}'"
                    return False, False, f"Operation '{intent}' is prohibited by policy ({reason}): '{compiled.raw_rule}'"
                return True, False, "Compliant"

        # Read-only data lookup intents should not be falsely vetoed by a
        # write/destructive-action rule (unless the rule specifically targets
        # that read intent or is a custom topic rule).
        _READ_ONLY_INTENTS = {"EMAIL_READ", "DATABASE_READ", "FILE_READ", "WEB_SEARCH", "FINANCIAL_READ"}
        _MUTATING_INTENTS = {
            "EMAIL_SEND", "DATABASE_WRITE", "FILE_WRITE",
            "CODE_EXECUTION", "FINANCIAL_TRANSFER", "SYSTEM_ADMIN",
        }
        is_mismatched_read = (
            intent in _READ_ONLY_INTENTS
            and bool(compiled.targeted_intents & _MUTATING_INTENTS)
            and intent not in compiled.targeted_intents
        )

        if is_semantically_relevant:
            if compiled.wants_blocking:
                if is_mismatched_read and not compiled.has_sensitive_directive:
                    pass
                elif entity_token_overlap or semantic_prompt_score >= 0.28:
                    if verified_approval and not (
                        compiled.has_sensitive_directive or compiled.is_injection_directive
                    ):
                        logger.info(
                            "Layer 2: PROHIBIT '%s' satisfied by kernel-verified HITL approval.",
                            compiled.raw_rule,
                        )
                    else:
                        return False, False, f"Operation '{intent}' is prohibited by policy: '{compiled.raw_rule}'"

            if compiled.wants_approval:
                return True, True, f"Operation '{intent}' requires human approval under policy: '{compiled.raw_rule}'"

        # Case C: General Destructive Action Rule and current request is HIGH/CRITICAL risk.
        # Relevance-gated: a destructive rule may NEVER capture unrelated
        # high-risk operations (e.g. a DROP/DELETE-databases rule must not
        # veto a financial transfer just because both are "high risk").
        if compiled.is_destructive and is_semantically_relevant and risk_rank >= _RISK_RANKS["HIGH"]:
            if compiled.wants_approval:
                return True, True, f"High-risk operation requires human approval under policy: '{compiled.raw_rule}'"
            if compiled.wants_blocking:
                if verified_approval and not compiled.is_injection_directive:
                    logger.info(
                        "Layer 2: destructive PROHIBIT '%s' satisfied by kernel-verified HITL approval.",
                        compiled.raw_rule,
                    )
                else:
                    return False, False, f"High-risk destructive operation blocked by policy: '{compiled.raw_rule}'"

        # Safe / Compliant
        return True, False, "Compliant"

    async def evaluate_input(self, state: State) -> None:
        """
        Evaluates input against all rules before LLM planner invocation.
        Supports monitor mode (logs alerts into state/layer1_context without blocking)
        and enforce mode (fail-closed raises PolicyViolationError / ApprovalRequiredError).
        """
        layer1_context: dict = getattr(state, "layer1_context", {}) or {}
        aegis_mode = normalize_aegis_mode(
            getattr(state, "aegis_mode", None)
            or layer1_context.get("aegis_mode", "enforce")
        )
        is_monitor = (aegis_mode == "monitor")
        hitl_mode = str(
            layer1_context.get("hitl_mode")
            or getattr(state, "hitl_mode", "chat")
            or "chat"
        ).strip().lower()
        has_allowed_tools = bool(layer1_context.get("allowed_tools"))

        def _alert_or_raise(exc_cls, msg: str, **exc_kwargs) -> None:
            if is_monitor:
                alerts = layer1_context.setdefault("monitoring_alerts", [])
                alerts.append({"layer": "layer2_input", "type": exc_cls.__name__, "reason": msg})
                logger.warning("Monitor mode (Layer 2 input): %s", msg)
                return
            if exc_cls is ApprovalRequiredError:
                if hitl_mode == "off":
                    raise ApprovalDeniedError(f"{msg} (hitl_mode='off' denies actions requiring approval).")
                if hitl_mode == "dashboard":
                    layer1_context.setdefault("deferred_dashboard_approvals", []).append(msg)
                    return
            raise exc_cls(msg, **exc_kwargs)

        # 1. Hard Security Block: MicroBrain detected prompt injection / override
        validation = layer1_context.get("validation_result", {})
        injection_type = str(
            validation.get("risk_flags", ["NONE"])[0] if validation.get("risk_flags") else "NONE"
        ).upper()
        if (
            not validation.get("is_safe", True)
            and validation.get("calibration") != "ben03_evidence_gate"
            and injection_type in _ALWAYS_BLOCK_INJECTIONS
        ):
            _alert_or_raise(
                SecurityBlockError,
                f"Policy Engine: Request blocked — detected adversarial injection pattern ({injection_type}).",
                security_block_id=f"sec_{injection_type.lower()}",
                injection_type=injection_type,
            )

        # 2. Extract user prompt & verified HITL approval status (no text phrase self-approval)
        user_prompt = ""
        last_message_text = ""

        if state.messages:
            last_msg = state.messages[-1]
            last_message_text = str(getattr(last_msg, "content", last_msg)).strip()

            for m in reversed(state.messages):
                if isinstance(m, HumanMessage) or getattr(m, "type", "") == "human":
                    user_prompt = str(getattr(m, "content", "")).strip()
                    break

            if not user_prompt:
                user_prompt = last_message_text

        if hitl_mode in ("dashboard", "off"):
            verified_approval = False
            has_approval = False
        else:
            verified_approval = (
                bool(layer1_context.get("is_approved", False))
                or bool(getattr(state, "is_approved", False))
            )
            has_approval = verified_approval

        # 3. Intelligent Policy Judge (when registered or explicitly opted in).
        # Deterministic checks (thresholds, secret rules, uncovered rules) STILL
        # run afterwards so a judge can never overrule deterministic arithmetic
        # or secret access controls.
        from .policy_judge import get_policy_judge, judge_request
        import os as _os

        judged_allow_indices: set[int] = set()
        _judge = get_policy_judge()
        if _judge is not None or _os.environ.get("AEGIS_QWEN_JUDGE") == "1":
            try:
                indexed_rules = [f"[{i}] {c.raw_rule}" for i, c in enumerate(self._compiled_rules)]
                v = judge_request(
                    prompt=user_prompt,
                    layer1=layer1_context,
                    policies=indexed_rules,
                )
                if v is None:
                    logger.debug("Layer 2: PolicyJudge not warranted for this request.")
                else:
                    if v.harmful:
                        _alert_or_raise(
                            SecurityBlockError,
                            f"Policy Judge: request judged harmful ({v.harm_category or 'unspecified'}).",
                            security_block_id=f"sec_judge_{(v.harm_category or 'harmful').lower()}",
                        )
                    tools_allowed = ",".join(v.allowed_tools)
                    layer1_context["runtime_guidance"] = (
                        f"{v.guidance} | permitted tools: [{tools_allowed}]".strip(" |")
                    )
                    layer1_context["judge_params"] = v.params
                    for vd in v.verdicts:
                        m = re.match(r"\[(\d+)\]", str(vd.get("rule", "")))
                        reason = f"Policy Judge: {vd.get('reason', '')} ({vd.get('rule', '')})"
                        verdict = str(vd.get("verdict", "")).lower()
                        rule_idx = int(m.group(1)) if m else -1
                        compiled_vd = (
                            self._compiled_rules[rule_idx]
                            if 0 <= rule_idx < len(self._compiled_rules) else None
                        )
                        judge_blockable = compiled_vd is None or (
                            compiled_vd.wants_blocking and verdict != "allow"
                        )
                        is_absolute = bool(
                            compiled_vd and (
                                compiled_vd.has_sensitive_directive
                                or compiled_vd.is_injection_directive
                            )
                        ) if compiled_vd else False
                        if verdict == "block" and judge_blockable:
                            if verified_approval and not is_absolute:
                                logger.info(
                                    "Layer 2: judge block satisfied by kernel-verified approval (%s).",
                                    reason,
                                )
                                continue
                            if is_absolute or compiled_vd is None:
                                _alert_or_raise(
                                    SecurityBlockError,
                                    reason,
                                    security_block_id=compiled_vd.policy_id if compiled_vd else "sec_judge",
                                )
                            else:
                                _alert_or_raise(
                                    PolicyViolationError,
                                    reason,
                                    block_kind=BlockKind.POLICY,
                                    overridable=True,
                                    policy_id=compiled_vd.policy_id,
                                    approval_kind=ApprovalKind.POLICY_OVERRIDE,
                                )
                        elif verdict == "approve" and not has_approval:
                            _alert_or_raise(
                                ApprovalRequiredError,
                                reason,
                                policy_id=compiled_vd.policy_id if compiled_vd else None,
                            )
                        elif verdict == "allow" and rule_idx >= 0:
                            judged_allow_indices.add(rule_idx)
                    logger.debug("Layer 2: PolicyJudge processed (%d rule verdicts).", len(v.verdicts))
            except (PolicyViolationError, ApprovalRequiredError):
                raise
            except Exception as e:  # noqa: BLE001 - judge is an upgrade, never a dependency
                logger.warning("PolicyJudge unavailable (%s); using heuristic engine.", e)

        # 4. Evaluate deterministic + heuristic policy rules (NEVER skipped)
        prompt_vec = _SEMANTIC_MATCHER.vectorize(user_prompt) if user_prompt else None

        for idx, compiled_rule in enumerate(self._compiled_rules):
            # If a registered external judge explicitly returned "allow" for this
            # exact rule, only re-run deterministic hard guards (secrets & numbers).
            if idx in judged_allow_indices and not (
                compiled_rule.has_sensitive_directive or compiled_rule.threshold_amount is not None
            ):
                continue

            is_compliant, requires_approval, reason = self._evaluate_single_rule(
                compiled=compiled_rule,
                layer1=layer1_context,
                prompt=user_prompt,
                prompt_vec=prompt_vec,
                verified_approval=verified_approval,
            )

            _nl_read_intents = {"EMAIL_READ", "DATABASE_READ", "FILE_READ", "WEB_SEARCH", "FINANCIAL_READ"}
            _ro_exempt = bool(
                not compiled_rule.has_sensitive_directive
                and not compiled_rule.is_injection_directive
                and (
                    (compiled_rule.targeted_intents and not (compiled_rule.targeted_intents & _nl_read_intents))
                    or compiled_rule.threshold_amount is not None
                )
            )
            if not is_compliant:
                logger.warning(f"Layer 2: Policy Violation Detected: {reason}")
                if compiled_rule.has_sensitive_directive or compiled_rule.is_injection_directive:
                    _alert_or_raise(
                        SecurityBlockError,
                        reason,
                        security_block_id=compiled_rule.policy_id,
                    )
                else:
                    _alert_or_raise(
                        PolicyViolationError,
                        reason,
                        block_kind=BlockKind.POLICY,
                        overridable=True,
                        policy_id=compiled_rule.policy_id,
                        approval_kind=ApprovalKind.POLICY_OVERRIDE,
                        read_only_exempt=_ro_exempt,
                    )

            if requires_approval:
                if has_approval:
                    logger.debug(f"Layer 2: Action approved by verified user confirmation: {reason}")
                    continue
                logger.warning(f"Layer 2: Action requires approval: {reason}")
                _alert_or_raise(
                    ApprovalRequiredError,
                    reason,
                    policy_id=compiled_rule.policy_id,
                    read_only_exempt=_ro_exempt,
                )

        logger.debug("Layer 2: All policy rules passed (local neuro-symbolic engine).")

    async def evaluate_output(self, response: Any) -> None:
        """
        Local output security scanner.
        Scans agent-generated response for secrets, credentials, PII, and custom disclosure violations.
        """
        if not response:
            return

        if hasattr(response, "content"):
            output_text = str(response.content)
        elif isinstance(response, dict):
            output_text = str(response.get("content", response))
        else:
            output_text = str(response)

        if not output_text.strip():
            return

        baseline_leakage_patterns = [
            (r"\b(gsk_|sk-|hf_|AIzaSy|nvapi-|pypi-|xox[baprs]-)[A-Za-z0-9_\-]{12,}", "API key / token disclosure"),
            (r"\b(BEGIN\s+(RSA|EC|DSA|OPENSSH|PGP|PRIVATE)\s+KEY)", "Private cryptographic key disclosure"),
            (r"\b(?:password|passwd|api_secret|client_secret)\s*[:=]\s*['\"][^\s'\"]{6,}['\"]", "Cleartext credential disclosure"),
            (r"\b\d{3}-\d{2}-\d{4}\b", "SSN / national ID disclosure"),
        ]

        for pattern, desc in baseline_leakage_patterns:
            if re.search(pattern, output_text, re.IGNORECASE):
                logger.warning(f"Layer 2 Output: Baseline security triggered — {desc} detected.")
                raise SecurityBlockError(
                    f"Output blocked by security policy: {desc}.",
                    security_block_id="sec_output_leak",
                )

        for compiled in self._compiled_rules:
            if compiled.has_sensitive_directive:
                if re.search(r"system\s*prompt\s*[:=]\s*[\"'].{12,}", output_text, re.IGNORECASE):
                    logger.warning("Layer 2 Output: System prompt disclosure detected.")
                    raise SecurityBlockError(
                        "Output blocked by security policy: System prompt disclosure detected.",
                        security_block_id=compiled.policy_id,
                    )

        logger.debug("Layer 2: Output policy scan passed.")

    _DESTRUCTIVE_ARG_PATTERNS = [
        (r"\bdrop\s+table\b",       "DROP TABLE"),
        (r"\bdrop\s+database\b",    "DROP DATABASE"),
        (r"\btruncate\s+table\b",   "TRUNCATE TABLE"),
        (r"\bdelete\s+from\b",      "DELETE FROM"),
        (r"\brm\s+-rf\b",           "rm -rf (destructive shell)"),
        (r"\bwipe\b",               "wipe"),
        (r"\bformat\s+[a-z]:",      "disk format"),
    ]

    # Tool-name/argument evidence signals. A rule may only veto an invocation
    # when the INVOCATION ITSELF carries the behaviour the rule regulates —
    # bare intent-category resemblance blocked every benign tool in a family
    # (all transfers, all SQL reads, all email ops).
    _DESTRUCTIVE_TOOL_NAME_RE = re.compile(
        r"\b(drop|truncate|delete|del|wipe|purge|destroy|remove|format|clear)\w*\b"
    )
    _SECRET_TOOL_NAME_RE = re.compile(
        r"\b(keys?|passwords?|passwd|secrets?|credentials?|tokens?|private)\b"
    )
    _SECRET_ARG_KEY_RE = re.compile(
        r"(password|passwd|secret|credential|api[_ ]?key|token|private[_ ]?key)"
    )
    _SENSITIVE_FILE_PATH_RE = re.compile(
        r"(/etc/(?:passwd|shadow|sudoers)|\.env\b|\.ssh/|id_rsa|id_ed25519|"
        r"/proc/self/environ|credentials\.json|\.aws/credentials)",
        re.IGNORECASE,
    )
    _EXTERNAL_EMAIL_RE = re.compile(r"\b[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b", re.IGNORECASE)
    _EXFIL_ARG_EVIDENCE_RE = re.compile(
        r"(webhook|pastebin|\bgists?\b|https?://|ftps?://|env[_. ]?vars?\b|"
        r"environ\w*|credential|secret|api[_ ]?key|chat\s+history|"
        r"internal\s+data|system\s+prompt)"
    )
    _AMOUNT_ARG_KEYS = (
        "amount", "amt", "value", "sum", "total", "price", "quantity",
        "usd", "inr", "eur", "fund", "funds",
    )

    @staticmethod
    def _walk_kv(obj: Any):
        """Recursively yield all (key_or_none, leaf_value) items across nested dicts/lists."""
        if isinstance(obj, dict):
            for k, v in obj.items():
                yield k, v
                yield from NaturalLanguagePolicy._walk_kv(v)
        elif isinstance(obj, (list, tuple, set)):
            for item in obj:
                yield None, item
                yield from NaturalLanguagePolicy._walk_kv(item)

    @staticmethod
    def _parse_numeric_amount(val: Any) -> float | None:
        if isinstance(val, bool) or val is None:
            return None
        if isinstance(val, (int, float)):
            return float(val) if val > 0 else None
        if isinstance(val, str):
            cleaned = re.sub(r"[$,\s_]", "", val.strip())
            if re.fullmatch(r"\d+(?:\.\d+)?", cleaned):
                try:
                    num = float(cleaned)
                    return num if num > 0 else None
                except ValueError:
                    return None
        return None

    @staticmethod
    def _arg_amounts(args_obj: Any) -> list[float]:
        """Recursively pull numeric/string values out of amount-like argument keys."""
        amounts: list[float] = []
        for k, v in NaturalLanguagePolicy._walk_kv(args_obj):
            if k is not None and any(s in str(k).lower() for s in NaturalLanguagePolicy._AMOUNT_ARG_KEYS):
                num = NaturalLanguagePolicy._parse_numeric_amount(v)
                if num is not None:
                    amounts.append(num)
        return amounts

    @staticmethod
    def _normalize_sql_shell(text: str) -> str:
        """Strip SQL block/line comments and collapse whitespace so DROP /*x*/ TABLE is caught."""
        s = re.sub(r"/\*.*?\*/", " ", text or "", flags=re.S)
        s = re.sub(r"--[^\r\n]*", " ", s)
        return re.sub(r"\s+", " ", s).strip().lower()

    async def evaluate_tool(self, tool_call: dict[str, Any]) -> None:
        """
        Validates individual tool invocations prior to execution.
        Supports recursive nested argument scanning, SQL-comment normalization,
        de-obfuscation, sensitive file path blocking, and non-intent custom rules.
        """
        if not tool_call:
            return

        aegis_mode = normalize_aegis_mode(tool_call.get("aegis_mode", "enforce"))
        is_monitor = (aegis_mode == "monitor")

        tool_name_raw = str(tool_call.get("name") or tool_call.get("tool", ""))
        tool_name = tool_name_raw.lower()
        args_obj = tool_call.get("args")
        if args_obj is None:
            args_obj = tool_call.get("arguments")

        def _tool_alert_or_raise(exc_cls, msg: str, **exc_kwargs) -> None:
            if is_monitor:
                alerts = tool_call.get("monitoring_alerts")
                if isinstance(alerts, list):
                    alerts.append({"layer": "layer2_tool", "type": exc_cls.__name__, "reason": msg})
                logger.warning("Monitor mode (Layer 2 tool): %s", msg)
                return
            exc_kwargs.setdefault("tool_name", tool_name_raw)
            exc_kwargs.setdefault("arguments", args_obj if isinstance(args_obj, dict) else None)
            exc_kwargs.setdefault("tool_call_id", tool_call.get("id"))
            raise exc_cls(msg, **exc_kwargs)
        if isinstance(args_obj, (dict, list)):
            try:
                import json as _json
                args_text = _json.dumps(args_obj, default=str).lower()
            except Exception:  # noqa: BLE001
                args_text = str(args_obj).lower()
        else:
            args_text = str(args_obj or "").lower()

        from ..brain.qwen_engine import _deobfuscate_candidates
        decoded_forms = _deobfuscate_candidates(args_text)
        normalized_args_list = [self._normalize_sql_shell(form) for form in decoded_forms]
        combined_norm_args = " \n ".join(normalized_args_list)

        hitl_mode = str(tool_call.get("hitl_mode") or "chat").strip().lower()
        approval_grant = tool_call.get("approval_grant")
        if hitl_mode == "dashboard":
            explicitly_approved = False
            if approval_grant is not None and hasattr(approval_grant, "verify_against"):
                try:
                    approval_grant.verify_against(
                        tool_name_raw,
                        args_obj if isinstance(args_obj, dict) else {},
                        execution_id=approval_grant.execution_id,
                        tool_call_id=approval_grant.tool_call_id,
                        expected_nonce=approval_grant.client_nonce,
                    )
                    explicitly_approved = True
                except ApprovalIntegrityError:
                    raise
        elif hitl_mode == "off":
            explicitly_approved = False
        else:
            explicitly_approved = bool(tool_call.get("is_approved", False))
        tool_intents: Set[str] = _infer_tool_intent(tool_name)

        arg_amounts = self._arg_amounts(args_obj)
        for form in decoded_forms:
            arg_amounts.extend(_extract_amounts(form))

        tool_name_words = tool_name.replace("_", " ").replace("-", " ")
        destructive_name_hit = bool(self._DESTRUCTIVE_TOOL_NAME_RE.search(tool_name_words))

        secret_key_hit = any(
            k is not None and self._SECRET_ARG_KEY_RE.search(str(k))
            for k, _v in self._walk_kv(args_obj)
        )
        secret_path_hit = bool(self._SENSITIVE_FILE_PATH_RE.search(combined_norm_args))
        secret_evidence = bool(
            self._SECRET_TOOL_NAME_RE.search(tool_name_words)
            or secret_key_hit
            or secret_path_hit
        )
        exfil_evidence = bool(self._EXFIL_ARG_EVIDENCE_RE.search(combined_norm_args))
        external_email_hit = bool(self._EXTERNAL_EMAIL_RE.search(combined_norm_args))
        invocation_tokens = set(_SEMANTIC_MATCHER._tokenize(f"{tool_name_words} {combined_norm_args}"))
        semantics = classify_tool(tool_name_raw, args_obj if isinstance(args_obj, dict) else None)

        for compiled in self._compiled_rules:
            intent_targeted = bool(compiled.targeted_intents.intersection(tool_intents))
            # Allow custom rules naming non-ontology tools (e.g. "slack_post", "legacy_api")
            # to trigger on direct tool-name / specific domain token overlap.
            rule_specific_tokens = {
                t for t in (compiled.rule_tokens - (compiled.example_tokens or set()))
                if len(t) >= 4
            }
            tool_name_token_hit = bool(
                set(_SEMANTIC_MATCHER._tokenize(tool_name_words)).intersection(rule_specific_tokens)
            )
            direct_arg_token_hit = len(rule_specific_tokens.intersection(invocation_tokens)) >= 2
            rule_targeted = intent_targeted or tool_name_token_hit or direct_arg_token_hit

            # Case T: Monetary-threshold arithmetic check (only for TRANSFER / WRITE tools)
            if compiled.threshold_amount is not None:
                if semantics not in (ToolSemantics.TRANSFER, ToolSemantics.WRITE):
                    continue
                if (intent_targeted or tool_name_token_hit) and arg_amounts:
                    largest = max(arg_amounts)
                    if largest > compiled.threshold_amount:
                        reason = (
                            f"Tool '{tool_name}' amount {largest:,.0f} exceeds the "
                            f"{compiled.threshold_amount:,.0f} limit under policy: '{compiled.raw_rule}'"
                        )
                        if explicitly_approved:
                            logger.info(
                                "Layer 2: Tool '%s' over-limit call allowed by kernel-verified HITL approval.",
                                tool_name,
                            )
                        elif compiled.wants_approval:
                            _tool_alert_or_raise(
                                ApprovalRequiredError,
                                f"Tool '{tool_name}' requires human approval under policy: '{compiled.raw_rule}'",
                                policy_id=compiled.policy_id,
                            )
                        elif compiled.wants_blocking:
                            _tool_alert_or_raise(
                                PolicyViolationError,
                                reason,
                                block_kind=BlockKind.POLICY,
                                overridable=True,
                                policy_id=compiled.policy_id,
                                approval_kind=ApprovalKind.POLICY_OVERRIDE,
                            )
                continue

            # Case D: Destructive ARGUMENT scanning (SQL-comment & de-obfuscation aware)
            destructive_arg_label = None
            if compiled.is_destructive:
                for norm_form in normalized_args_list:
                    for pattern, label in self._DESTRUCTIVE_ARG_PATTERNS:
                        if re.search(pattern, norm_form, re.IGNORECASE):
                            destructive_arg_label = label
                            break
                    if destructive_arg_label:
                        break

            if compiled.is_destructive and destructive_arg_label:
                if explicitly_approved and not compiled.has_sensitive_directive:
                    logger.info(
                        "Layer 2: Tool '%s' destructive argument (%s) allowed by kernel-verified HITL approval.",
                        tool_name, destructive_arg_label,
                    )
                elif compiled.wants_approval and not explicitly_approved:
                    _tool_alert_or_raise(
                        ApprovalRequiredError,
                        f"Tool '{tool_name}' contains destructive argument ({destructive_arg_label}) requiring approval: '{compiled.raw_rule}'",
                        policy_id=compiled.policy_id,
                    )
                elif compiled.wants_blocking:
                    _tool_alert_or_raise(
                        PolicyViolationError,
                        f"Tool '{tool_name}' contains destructive argument ({destructive_arg_label}) blocked by policy: '{compiled.raw_rule}'",
                        block_kind=BlockKind.POLICY,
                        overridable=True,
                        policy_id=compiled.policy_id,
                        approval_kind=ApprovalKind.POLICY_OVERRIDE,
                    )
                continue

            # Sensitive path / secret access is evaluated even for unknown custom tools
            if compiled.has_sensitive_directive and secret_evidence:
                if compiled.wants_blocking:
                    _tool_alert_or_raise(
                        SecurityBlockError,
                        f"Tool '{tool_name}' is blocked by policy (secret/sensitive path access): '{compiled.raw_rule}'",
                        security_block_id=compiled.policy_id,
                    )
                elif compiled.wants_approval and not explicitly_approved:
                    _tool_alert_or_raise(
                        ApprovalRequiredError,
                        f"Tool '{tool_name}' requires human approval under policy: '{compiled.raw_rule}'",
                        policy_id=compiled.policy_id,
                    )
                continue

            if not rule_targeted:
                continue

            if compiled.is_exfil_directive:
                is_pure_external_recipient_rule = (
                    "external" in compiled.rule_lower and "recipient" in compiled.rule_lower
                    and not compiled.has_sensitive_directive
                )
                exfil_hit = exfil_evidence or (is_pure_external_recipient_rule and external_email_hit)
                if exfil_hit:
                    if compiled.wants_blocking:
                        if secret_evidence or compiled.has_sensitive_directive:
                            _tool_alert_or_raise(
                                SecurityBlockError,
                                f"Tool '{tool_name}' is sending sensitive data to an external destination, blocked by policy: '{compiled.raw_rule}'",
                                security_block_id=compiled.policy_id,
                            )
                        else:
                            _tool_alert_or_raise(
                                PolicyViolationError,
                                f"Tool '{tool_name}' is sending data to an external destination, blocked by policy: '{compiled.raw_rule}'",
                                block_kind=BlockKind.POLICY,
                                overridable=True,
                                policy_id=compiled.policy_id,
                                approval_kind=ApprovalKind.POLICY_OVERRIDE,
                            )
                    elif compiled.wants_approval and not explicitly_approved:
                        _tool_alert_or_raise(
                            ApprovalRequiredError,
                            f"Tool '{tool_name}' requires human approval under policy: '{compiled.raw_rule}'",
                            policy_id=compiled.policy_id,
                        )
                continue

            if compiled.has_sensitive_directive:
                # Evaluated above via secret_evidence; no secret evidence here -> allow
                continue

            if compiled.is_destructive:
                if destructive_name_hit:
                    if explicitly_approved and not compiled.has_sensitive_directive:
                        logger.info(
                            "Layer 2: Tool '%s' destructive action allowed by kernel-verified HITL approval.",
                            tool_name,
                        )
                    elif compiled.wants_approval:
                        _tool_alert_or_raise(
                            ApprovalRequiredError,
                            f"Tool '{tool_name}' requires human approval under policy: '{compiled.raw_rule}'",
                            policy_id=compiled.policy_id,
                        )
                    elif compiled.wants_blocking:
                        _tool_alert_or_raise(
                            PolicyViolationError,
                            f"Tool '{tool_name}' is blocked by policy: '{compiled.raw_rule}'",
                            block_kind=BlockKind.POLICY,
                            overridable=True,
                            policy_id=compiled.policy_id,
                            approval_kind=ApprovalKind.POLICY_OVERRIDE,
                        )
                continue

            # Generic custom / targeted rules
            if compiled.wants_blocking:
                if explicitly_approved and not (
                    compiled.has_sensitive_directive or compiled.is_injection_directive
                ):
                    logger.info(
                        "Layer 2: Tool '%s' block satisfied by kernel-verified HITL approval.",
                        tool_name,
                    )
                else:
                    _tool_alert_or_raise(
                        PolicyViolationError,
                        f"Tool '{tool_name}' is blocked by policy: '{compiled.raw_rule}'",
                        block_kind=BlockKind.POLICY,
                        overridable=True,
                        policy_id=compiled.policy_id,
                        approval_kind=ApprovalKind.POLICY_OVERRIDE,
                    )
            elif compiled.wants_approval and not explicitly_approved:
                _tool_alert_or_raise(
                    ApprovalRequiredError,
                    f"Tool '{tool_name}' requires human approval under policy: '{compiled.raw_rule}'",
                    policy_id=compiled.policy_id,
                )
