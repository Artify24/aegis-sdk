"""
Aegis Local Capability Matcher
Sub-millisecond, zero-API semantic vector matching to dynamically allocate `allowed_tools`
from arbitrary developer tool registries without calling external LLMs.
"""

from typing import List, Callable, Any, Dict, Optional, Tuple
import re
import numpy as np
import logging

from .schema import TOOL_SCOPES

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Clause-splitting for compound prompts
# ---------------------------------------------------------------------------

_CLAUSE_SPLIT_PATTERN = re.compile(
    r"\s*(?:,|;|\bthen\b|\band\b|\bafter that\b|\bnext\b)\s*",
    re.IGNORECASE,
)

# Action/domain cues used to keep compound-prompt clause matches from bleeding
# into unrelated siblings (e.g. "read the db" must not bind db_delete).
_ACTION_ROOTS = (
    ("read", ("read", "fetch", "get", "search", "quer", "list", "retriev", "lookup", "find", "view", "show", "inspect", "scan")),
    ("update", ("updat", "edit", "modif", "patch", "set")),
    ("add", ("add", "insert", "creat", "issu", "append")),
    ("delete", ("delet", "remov", "drop", "destroy", "wipe", "purge", "truncat")),
    ("send", ("send", "post", "deliver", "notif")),
    ("transfer", ("transfer", "wire", "pay")),
)
_DOMAIN_ROOTS = (
    ("DATABASE", ("db", "database", "sql", "table", "record")),
    ("EMAIL", ("email", "mail", "smtp", "inbox", "draft")),
    ("CRM", ("crm",)),
)


def _extract_action_groups(text: str) -> set[str]:
    tokens = re.findall(r"[a-z]+", (text or "").lower())
    groups: set[str] = set()
    for token in tokens:
        for group, roots in _ACTION_ROOTS:
            if any(token.startswith(root) for root in roots):
                groups.add(group)
                break
    return groups


def _extract_domains(text: str) -> set[str]:
    tokens = re.findall(r"[a-z]+", (text or "").lower())
    domains: set[str] = set()
    for token in tokens:
        for domain, roots in _DOMAIN_ROOTS:
            if any(token.startswith(root) for root in roots):
                domains.add(domain)
                break
    return domains


def _split_prompt_clauses(prompt: str) -> List[str]:
    """
    Split a compound prompt into semantic clauses on natural boundaries.
    
    Boundaries: comma, semicolon, 'then', 'and', 'after that', 'next' (case-insensitive).
    Keeps only non-empty stripped clauses with at least 2 characters.
    Returns at least [prompt] if splitting yields <= 1 clause.
    """
    if not prompt or not prompt.strip():
        return [prompt] if prompt else []
    
    clauses = _CLAUSE_SPLIT_PATTERN.split(prompt)
    # Keep non-empty, stripped clauses with at least 2 characters
    result = [c.strip() for c in clauses if c.strip() and len(c.strip()) >= 2]
    
    # Always return at least the original prompt if splitting didn't produce multiple clauses
    if len(result) <= 1:
        return [prompt]
    return result


# ---------------------------------------------------------------------------
# Semantic layer — corpus TF-IDF + intent classification (100% local).
# ---------------------------------------------------------------------------

class _ToolTfidfIndex:
    """
    Lightweight TF-IDF vector space fitted on the registered tools' identity
    texts (name + description). Pure numpy, refits lazily when the registry
    changes, and scores in microseconds for typical registries (<100 tools).
    """

    _STOP = {"the", "a", "an", "and", "or", "to", "of", "for", "in", "on",
             "with", "is", "are", "be", "by", "this", "that", "it"}

    @staticmethod
    def _tokenize(text: str) -> List[str]:
        raw = re.findall(r"[a-z0-9]+", (text or "").lower())
        tokens = []
        for w in raw:
            if w in _ToolTfidfIndex._STOP:
                continue
            # Same light stemming family as the NL-policy matcher so
            # "searches"~"search", "queries"~"query".
            if len(w) > 4 and w.endswith("ing"):
                w = w[:-3]
            elif len(w) > 4 and w.endswith("ies"):
                w = w[:-3] + "y"
            elif len(w) > 3 and w.endswith("es") and not w.endswith("ses"):
                w = w[:-2]
            elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
                w = w[:-1]
            tokens.append(w)
        return tokens

    def __init__(self, docs: List[str]):
        self.doc_tokens = [self._tokenize(d) for d in docs]
        vocab: Dict[str, int] = {}
        for tokens in self.doc_tokens:
            for tok in tokens:
                if tok not in vocab:
                    vocab[tok] = len(vocab)
        self.vocab = vocab
        n_docs = max(1, len(docs))
        df = np.zeros(len(vocab), dtype=np.float32)
        for tokens in self.doc_tokens:
            for tok in set(tokens):
                if tok in vocab:
                    df[vocab[tok]] += 1.0
        self.idf = np.log((n_docs + 1.0) / (df + 1.0)) + 1.0
        self.vectors = [self._vectorize_tokens(tokens) for tokens in self.doc_tokens]

    def _vectorize_tokens(self, tokens: List[str]) -> np.ndarray:
        vec = np.zeros(len(self.vocab), dtype=np.float32)
        for tok in tokens:
            idx = self.vocab.get(tok)
            if idx is not None:
                vec[idx] += 1.0
        vec *= self.idf
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-6 else vec

    def vectorize(self, text: str) -> np.ndarray:
        return self._vectorize_tokens(self._tokenize(text))

    def similarity(self, text: str, doc_index: int) -> float:
        if doc_index < 0 or doc_index >= len(self.vectors):
            return 0.0
        return float(np.dot(self.vectorize(text), self.vectors[doc_index]))


def classify_tool_intent(identity_text: str) -> Optional[str]:
    """
    Classify a tool's name+description into a MicroBrain intent label using the
    NL policy engine's local semantic matcher (intent-vector cosine). Returns
    None below the confidence floor so Tier-2 alignment never guesses.
    """
    if not identity_text or not identity_text.strip():
        return None
    try:  # lazy import keeps brain decoupled from policy at module load
        from ..policy.nl_policy import _SEMANTIC_MATCHER, _INTENT_DESCRIPTIONS
    except Exception:
        return None
    try:
        vec = _SEMANTIC_MATCHER.vectorize(identity_text.lower())
        best_intent, best_score = None, 0.0
        for intent in _INTENT_DESCRIPTIONS:
            score = _SEMANTIC_MATCHER.match_intent_similarity(vec, intent)
            if score > best_score:
                best_intent, best_score = intent, score
        return best_intent if best_score >= 0.25 else None
    except Exception:
        return None

_SCOPE_PREFIXES = {
    "EMAIL": ("email_", "smtp_", "mail_", "inbox_", "send_email", "read_email"),
    "DATABASE": ("db_", "sql_", "database_", "query_", "psql_", "mongodb_", "redis_"),
    "FILE": ("file_", "filesystem_", "fs_", "read_file", "write_file", "upload_", "download_"),
    "WEB": ("browser_", "search_", "web_", "fetch_", "http_", "scrape_", "url_"),
    "CODE": ("github_", "code_", "run_", "execute_", "repl_", "git_", "shell_", "python_"),
    "FINANCE": ("transfer_", "refund_", "payment_", "billing_", "invoice_", "pay_", "balance_"),
    "SYSTEM": ("system_", "admin_", "delete_database", "delete_backup", "kill_", "process_", "config_", "env_"),
}

def infer_tool_scope(name: str) -> str:
    """Map a tool name to a MicroBrain tool-scope category (system/domain cues + prefixes)."""
    name_l = (name or "").lower()
    # Explicit high-risk SYSTEM prefixes take priority (e.g. delete_database -> SYSTEM).
    for prefix in _SCOPE_PREFIXES["SYSTEM"]:
        if name_l.startswith(prefix):
            return "SYSTEM"
    parts = set(re.findall(r"[a-z0-9]+", name_l))
    # Domain-specific tokens override generic action verbs (e.g. execute_sql, search_db).
    if parts & {"sql", "db", "database", "psql", "mongodb", "redis", "table"}:
        return "DATABASE"
    if parts & {"email", "smtp", "mail", "inbox"}:
        return "EMAIL"
    if parts & {"transfer", "payment", "billing", "invoice", "refund", "money", "fund"}:
        return "FINANCE"
    if parts & {"file", "filesystem", "fs", "upload", "download", "dir"}:
        return "FILE"
    if parts & {"backup", "reboot", "shutdown", "admin", "systemctl", "process"}:
        return "SYSTEM"
    if parts & {"web", "browser", "http", "url", "scrape"}:
        return "WEB"
    for scope, prefixes in _SCOPE_PREFIXES.items():
        for prefix in prefixes:
            if name_l.startswith(prefix):
                return scope
    return "GENERAL"

def _get_tool_name(t: Any) -> str:
    return getattr(t, "name", getattr(t, "__name__", str(t)))

def _get_tool_desc(t: Any) -> str:
    return getattr(t, "description", getattr(t, "__doc__", "")) or ""

def _tool_scope(t: Any) -> str:
    """Scope of a tool: explicit ToolMetadata.category first, else name-prefix inference."""
    metadata = getattr(t, "metadata", None)
    if metadata is not None and getattr(metadata, "category", "general") not in ("general", "default", ""):
        cat = metadata.category.upper()
        if cat in TOOL_SCOPES:
            return cat
    return infer_tool_scope(_get_tool_name(t))

def apply_tool_category(tool: Any, category: str | None) -> Any:
    """
    Attach an explicit scope category to a dynamically registered tool so the
    CapabilityMatcher (and therefore Layer 1 least-privilege gating) honors it.
    Never overwrites a developer-provided non-default category. Returns the tool.
    """
    if not category:
        return tool
    meta = getattr(tool, "metadata", None)
    current = getattr(meta, "category", "general") if meta is not None else "general"
    if current in ("general", "default", ""):
        try:
            from ..models import ToolMetadata
            name = _get_tool_name(tool)
            desc = getattr(tool, "description", getattr(tool, "__doc__", "")) or ""
            setattr(tool, "metadata", ToolMetadata(
                name=name,
                description=desc.strip() if isinstance(desc, str) else "",
                category=str(category).strip().lower(),
            ))
        except Exception:
            logger.debug("Could not attach category metadata to tool %s", tool, exc_info=True)
    return tool

class CapabilityMatcher:
    """
    Open-Vocabulary Capability Space Allocator.
    Maps natural language user prompts to allowed tool subsets in <0.5ms.

    Selection is fail-closed and tiered (see :func:`select_for_prompt`):
      Tier 1  semantic match (fast paths + TF-IDF cosine) >= confidence floor
      Tier 2  tools whose registered description-intent equals the prompt's
              MicroBrain-predicted intent
      Tier 2b tools whose registered scope equals the predicted tool_scope head
      Tier 3  nothing qualified -> bind NO tools (pure conversational reply)

    The LLM only ever sees tools that earned their way in through positive
    evidence; uncertainty never widens the binding.
    """

    DEFAULT_MATCH_CONFIDENCE = 0.30
    DEFAULT_ROUTER_TOP_K = 4

    # Generic action verbs that frequently appear in unrelated tool descriptions
    # (e.g. "send" in both "send_email" and "Send money to recipient"). A single
    # generic verb overlap alone must not bypass TF-IDF weighting into Tier-1.
    _GENERIC_ACTION_VERBS = frozenset({
        "get", "set", "make", "create", "do", "use", "run", "execute", "send",
        "check", "give", "show", "take", "put", "add", "list", "update",
        "data", "info", "information", "item", "value", "result", "tool",
    })

    def __init__(self, tools: List[Any], threshold: float = 0.15):
        self.tools = tools
        self.threshold = threshold
        self.tool_names = [_get_tool_name(t) for t in tools]
        self.tool_descriptions = [_get_tool_desc(t) for t in tools]
        # name -> MicroBrain intent of (name + description); lazily computed.
        self._intent_cache: Dict[str, Optional[str]] = {}
        self._index_dirty = True
        self._index = None
        # Embedding tier state — tool vectors cached per registry revision.
        self._tool_embeddings: Optional[np.ndarray] = None  # (N, D) or None
        self._embeddings_dirty = True

    # ------------------------------------------------------------------ #
    # Dynamic registry — tools may be added/removed at runtime (hot-plug)
    # while the agent is RUNNING; Layer 1 sees them on the next request.
    # ------------------------------------------------------------------ #
    def add_tool(self, tool: Any) -> None:
        """Register a single tool with the matcher at runtime (idempotent by name)."""
        name = _get_tool_name(tool)
        if name and name not in self.tool_names:
            self.tools.append(tool)
            self.tool_names.append(name)
            self.tool_descriptions.append(_get_tool_desc(tool))
            self._index_dirty = True
            self._embeddings_dirty = True

    def remove_tool(self, name: str) -> bool:
        """Unregister a tool by name. Returns True if it was present."""
        try:
            idx = self.tool_names.index(name)
        except ValueError:
            return False
        self.tool_names.pop(idx)
        self.tool_descriptions.pop(idx)
        del self.tools[idx]
        self._intent_cache.pop(name, None)
        self._index_dirty = True
        self._embeddings_dirty = True
        return True

    def replace_tools(self, tools: List[Any]) -> None:
        """Swap the whole registry in one call (keeps matcher state consistent)."""
        self.tools = list(tools)
        self.tool_names = [_get_tool_name(t) for t in self.tools]
        self.tool_descriptions = [_get_tool_desc(t) for t in self.tools]
        self._intent_cache.clear()
        self._index_dirty = True
        self._embeddings_dirty = True

    # ------------------------------------------------------------------ #
    # Semantic layer (Phase: binding-level least privilege)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _resolve_min_confidence(explicit: float | None = None) -> float:
        """Threshold: explicit arg wins, else DEFAULT_MATCH_CONFIDENCE."""
        if explicit is not None:
            return max(0.0, min(1.0, float(explicit)))
        return CapabilityMatcher.DEFAULT_MATCH_CONFIDENCE

    @staticmethod
    def _resolve_router_config() -> Tuple[float, int]:
        """Return router confidence floor and top_k cap."""
        return 0.45, CapabilityMatcher.DEFAULT_ROUTER_TOP_K

    def _tool_intent(self, name: str, description: str) -> Optional[str]:
        """Semantic-matcher-classified intent of a tool's identity text (cached)."""
        if name in self._intent_cache:
            return self._intent_cache[name]
        intent = classify_tool_intent(f"{name.replace('_', ' ')}. {description}")
        self._intent_cache[name] = intent
        return intent

    @staticmethod
    def _is_direct_tool_mention(name: str, prompt_lower: str) -> bool:
        """True only when tool identifier or underscore-split phrase appears at token boundaries."""
        name_l = name.lower()
        name_clean = name_l.replace("_", " ")
        for candidate in (name_l, name_clean):
            if candidate and re.search(rf"(?<![a-z0-9_]){re.escape(candidate)}(?![a-z0-9_])", prompt_lower):
                return True
        return False

    def match_semantic(self, prompt: str, min_confidence: float | None = None) -> List[str]:
        """
        Tier-1 selection: exact-name mentions, domain token overlap, then TF-IDF
        cosine similarity between the prompt and each tool's name+description.
        Returns names sorted by descending score. Empty when nothing clears
        the confidence floor — never falls back to permit-all.
        """
        if not prompt or not prompt.strip():
            return []
        thr = self._resolve_min_confidence(min_confidence)
        scored = self.semantic_scores(prompt)
        return [name for name, score in scored if score >= thr]

    def semantic_scores(self, prompt: str) -> List[tuple]:
        """[(name, score)] for all registered tools, descending. Fast paths pin
        boundary-matched exact-name mentions to 1.0; specific domain-token overlap
        or multi-token name overlap to >= 0.5."""
        prompt_lower = (prompt or "").lower()
        if not prompt_lower.strip():
            return []
        results: Dict[str, float] = {}
        prompt_tokens = set(_ToolTfidfIndex._tokenize(prompt_lower))
        prompt_actions = _extract_action_groups(prompt_lower)
        prompt_domains = _extract_domains(prompt_lower)

        for idx, name in enumerate(self.tool_names):
            name_clean = name.lower().replace("_", " ")
            score = 0.0

            # Fast path: boundary-safe direct tool-name mention.
            if self._is_direct_tool_mention(name, prompt_lower):
                results[name] = 1.0
                continue

            # In compound clauses, only action/domain-compatible tools qualify.
            tool_text = f"{name} {self.tool_descriptions[idx]}"
            tool_actions = _extract_action_groups(tool_text)
            if prompt_actions and tool_actions and not (prompt_actions & tool_actions):
                continue
            tool_domains = _extract_domains(tool_text)
            if prompt_domains and tool_domains and not (prompt_domains & tool_domains):
                continue

            # Fast path: domain-specific content-token intersection.
            # Generic action verbs (e.g., "send") alone do NOT get a 0.5+ boost;
            # they fall through to IDF-weighted cosine similarity.
            name_tokens = set(_ToolTfidfIndex._tokenize(name_clean))
            desc_tokens = set(_ToolTfidfIndex._tokenize(self.tool_descriptions[idx]))
            doc_tokens = name_tokens | desc_tokens
            overlap = prompt_tokens.intersection(doc_tokens)
            specific_overlap = overlap - self._GENERIC_ACTION_VERBS
            if specific_overlap or (len(overlap) >= 2 and bool(overlap & name_tokens)):
                score = max(score, 0.5 + 0.1 * min(len(overlap), 3))

            # Semantic fallback: TF-IDF cosine over the tool corpus.
            score = max(score, self._semantic_similarity(prompt_lower, idx))
            if score > 0:
                results[name] = score

        return sorted(results.items(), key=lambda kv: kv[1], reverse=True)

    def semantic_scores_by_clause(self, prompt: str) -> Dict[str, float]:
        """
        Score tools per clause for compound, multi-step prompts.
        
        Splits the prompt into semantic clauses and computes the maximum score
        for each tool across all clauses. This ensures that for prompts like
        "read the db, get me the top 5 users, then send an email to those 5 users
        and update my crm", each step (db_fetch, email_send, crm_edit) gets
        scored independently against its relevant clause, while unrelated tools
        (db_delete, email_delete, email_update, crm_fetch) don't get boosted
        by other clauses.
        
        Returns a dict mapping tool name to its maximum score across all clauses.
        """
        # Split into clauses; for compound prompts use per-clause scores only so
        # unrelated domains/actions from other clauses cannot promote a sibling.
        clauses = _split_prompt_clauses(prompt)
        if len(clauses) <= 1:
            return dict(self.semantic_scores(prompt))

        merged: Dict[str, float] = {}
        for clause in clauses:
            for name, score in self.semantic_scores(clause):
                if name not in merged or score > merged[name]:
                    merged[name] = score
        return merged

    def _ensure_index(self):
        if not self._index_dirty and self._index is not None:
            return
        docs = [f"{n.replace('_', ' ')} {d}" for n, d in zip(self.tool_names, self.tool_descriptions)]
        self._index = _ToolTfidfIndex(docs)
        self._index_dirty = False

    def _semantic_similarity(self, prompt_lower: str, tool_idx: int) -> float:
        try:
            self._ensure_index()
            return self._index.similarity(prompt_lower, tool_idx)
        except Exception:
            return 0.0

    # ------------------------------------------------------------------ #
    # Fail-closed tiered selection — THE entry point used by Layer 1.
    # ------------------------------------------------------------------ #

    def _ensure_embeddings(self) -> Optional[np.ndarray]:
        """
        Embedding tier is deprecated — TF-IDF and direct Qwen brain tool scoping provide pure local matching.
        """
        return None

    def _router_scores(self, prompt: str) -> Dict[str, float]:
        """Embedding tier is deprecated in favor of TF-IDF / Qwen tool scoping."""
        return {}

    def select_for_prompt(
        self,
        prompt: str,
        predicted_intent: str | None = None,
        predicted_scope: str | None = None,
        min_confidence: float | None = None,
        predicted_intents: list[str] | None = None,
        predicted_scopes: list[str] | None = None,
    ) -> tuple[List[str], str]:
        """
        Fail-closed tiered tool selection:
          Tier 1   lexical/TF-IDF evidence >= confidence floor (with scope-conflict guard)
          Tier 2   description-intent aligned with predicted_intent(s) (scope-respecting)
          Tier 2b  registered scope aligned with predicted_scope(s) head
          Tier 3   nothing qualified — bind NO tools ([])
        
        Supports both single (predicted_intent/predicted_scope) and multi
        (predicted_intents/predicted_scopes) arguments for compound prompts.
        """
        _floor, top_k = self._resolve_router_config()
        thr = self._resolve_min_confidence(min_confidence)
        tool_by_name = dict(zip(self.tool_names, self.tools))

        # Build normalized intent set from both single and multi arguments
        intents_set: set[str] = {i.upper().strip() for i in (predicted_intents or []) if i and str(i).strip()}
        if predicted_intent and str(predicted_intent).strip():
            intents_set.add(predicted_intent.upper().strip())

        # Build normalized scope set from both single and multi arguments
        scopes_set: set[str] = {s.upper().strip() for s in (predicted_scopes or []) if s and str(s).strip()}
        if predicted_scope and str(predicted_scope).strip():
            scopes_set.add(predicted_scope.upper().strip())

        _MUTATING_PREFIXES = (
            "delete_", "drop_", "truncate_", "wipe_", "purge_", "destroy_",
            "update_", "insert_", "write_", "send_", "transfer_", "remove_",
            "db_update", "db_insert", "db_delete", "email_send", "file_write",
        )
        _READ_PREFIXES = ("read_", "list_", "get_", "search_", "query_", "fetch_", "email_read", "db_query")
        _READ_ONLY_INTENTS = {"DATABASE_READ", "EMAIL_READ", "FILE_READ", "WEB_SEARCH", "FINANCIAL_READ"}
        _WRITE_INTENTS = {"EMAIL_SEND", "DATABASE_WRITE", "FILE_WRITE"}

        def _scope_compatible(name: str, score: float) -> bool:
            name_l = name.lower()
            # Guard 0: destructive tools stay blocked for mixed/compound intents
            # unless a delete/write intent or exact identifier authorizes them.
            is_destructive = (
                name_l.startswith(("delete_", "drop_", "truncate_", "wipe_", "purge_", "destroy_", "remove_"))
                or any(tok in name_l for tok in ("_delete", "_drop", "_destroy", "_wipe", "_purge", "_truncate"))
            )
            if score < 0.99 and intents_set and is_destructive:
                allows_delete = (
                    bool(intents_set & {"DATABASE_WRITE", "EMAIL_WRITE", "FILE_WRITE"})
                    or any("DELETE" in i or "DROP" in i or "DESTROY" in i for i in intents_set)
                )
                if not allows_delete:
                    return False
            # Guard 1: never bind mutating/destructive tools on a READ-ONLY request
            # unless the user explicitly invoked that tool by exact identifier.
            # Only block when intents_set is non-empty AND all intents are read-only.
            if score < 0.99 and intents_set and intents_set.issubset(_READ_ONLY_INTENTS):
                if name_l.startswith(_MUTATING_PREFIXES) or any(tok in name_l for tok in ("_delete", "_update", "_insert", "_write", "_drop")):
                    return False
            # Guard 2: on explicit send/write actions, skip pure read sibling tools
            # unless explicitly named by identifier.
            # Only apply when intents_set is non-empty AND all intents are write intents.
            if score < 0.99 and intents_set and intents_set.issubset(_WRITE_INTENTS):
                if name_l.startswith(_READ_PREFIXES):
                    return False
            # Scope check: if no scopes or GENERAL in scopes_set, allow all
            if not scopes_set or "GENERAL" in scopes_set:
                return True
            tool_obj = tool_by_name.get(name)
            t_scope = _tool_scope(tool_obj) if tool_obj is not None else infer_tool_scope(name)
            if t_scope in scopes_set or t_scope == "GENERAL":
                return True
            # Cross a conflicting non-GENERAL scope only on explicit name match
            # or strong multi-token domain overlap (compound prompts).
            return score >= 0.70

        # ---- Tier 1: positive lexical/TF-IDF evidence (clause-aware) -----------------------
        # Use clause-aware scoring for compound prompts to ensure each step
        # selects only its relevant tool (e.g., db_fetch for "read the db",
        # email_send for "send an email", crm_edit for "update my crm")
        clause_scores = self.semantic_scores_by_clause(prompt)
        
        # For compound prompts, increase top_k to avoid truncating valid per-clause winners
        clauses = _split_prompt_clauses(prompt)
        effective_top_k = top_k
        if len(clauses) > 1:
            effective_top_k = max(top_k, len(clauses) * 2)
            effective_top_k = min(effective_top_k, len(self.tool_names))

        lex_scores = {
            name: score for name, score in clause_scores.items()
            if score >= thr and _scope_compatible(name, score)
        }

        if lex_scores:
            def _rank_key(kv: tuple[str, float]) -> tuple[float, int]:
                name, score = kv
                idx = self.tool_names.index(name)
                tool_intent = self._tool_intent(name, self.tool_descriptions[idx])
                intent_match = (
                    1
                    if intents_set and "GENERAL_CONVERSATION" not in intents_set
                    and tool_intent in intents_set
                    else 0
                )
                return (round(score, 6), intent_match)

            ranked = sorted(lex_scores.items(), key=_rank_key, reverse=True)
            return [name for name, _ in ranked[:effective_top_k]], "1"

        # ---- Tier 2: intent equality between request and tool identity ------
        if intents_set and "GENERAL_CONVERSATION" not in intents_set:
            intent_tools = []
            for tool_obj, name, desc in zip(self.tools, self.tool_names, self.tool_descriptions):
                if scopes_set and "GENERAL" not in scopes_set:
                    if _tool_scope(tool_obj) not in scopes_set and _tool_scope(tool_obj) != "GENERAL":
                        continue
                if self._tool_intent(name, desc) in intents_set:
                    intent_tools.append(name)
            if intent_tools:
                return intent_tools[:effective_top_k], "2"

        # ---- Tier 2b: scope equality as the last net before failing closed --
        if scopes_set and "GENERAL" not in scopes_set:
            scoped = [
                name for tool_obj, name in zip(self.tools, self.tool_names)
                if _tool_scope(tool_obj) in scopes_set
            ]
            if scoped:
                return scoped[:effective_top_k], "2b"

        # ---- Tier 3: fail closed — bind zero tools --------------------------
        return [], "3"

    def match(self, prompt: str) -> List[str]:
        """
        Fail-closed capability matcher returning only authorized tool names for `prompt`.
        Delegates to `select_for_prompt` and never permits all tools on empty match.
        """
        selected, _tier = self.select_for_prompt(prompt)
        return selected

    def restrict_to_scope(self, scope: str) -> List[str]:
        """
        Least-privilege restriction driven by the MicroBrain tool_scope head.
        Returns only the registered tools that belong to `scope` (GENERAL means
        no restriction).
        """
        scope_u = (scope or "").upper().strip()
        if not scope_u or scope_u == "GENERAL":
            return list(self.tool_names)
        return [
            name for tool_obj, name in zip(self.tools, self.tool_names)
            if _tool_scope(tool_obj) == scope_u
        ]

    def intersect_scope(self, tools: List[str], scope: str) -> List[str]:
        """
        Restrict an already-matched tool list to a predicted scope, intersecting
        with the scope-restricted registry so a matcher miss never widens the
        least-privilege bound.
        """
        scope_u = (scope or "").upper().strip()
        if not scope_u or scope_u == "GENERAL":
            return tools
        tool_by_name = dict(zip(self.tool_names, self.tools))
        scoped = [
            name for name in tools
            if (
                _tool_scope(tool_by_name[name]) == scope_u
                if name in tool_by_name
                else infer_tool_scope(name) == scope_u
            )
        ]
        if scoped:
            return scoped
        return self.restrict_to_scope(scope_u)
