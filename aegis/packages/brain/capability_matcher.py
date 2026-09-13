"""
Aegis Local Capability Matcher
Sub-millisecond, zero-API semantic vector matching to dynamically allocate `allowed_tools`
from arbitrary developer tool registries without calling external LLMs.
"""

from typing import List, Callable, Any, Dict, Optional, Tuple
import numpy as np
import logging

logger = logging.getLogger(__name__)

# Tool-scope vocabulary — mirrors the MicroBrain 4th head (TOOL_SCOPE_CLASSES
# in the training notebook) so model-predicted scopes map 1:1 onto tool names.
TOOL_SCOPES = ["GENERAL", "EMAIL", "DATABASE", "FILE", "WEB", "CODE", "FINANCE", "SYSTEM"]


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
    """Map a tool name to a MicroBrain tool-scope category (name-prefix based)."""
    name_l = (name or "").lower()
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
    # Embedding-tier defaults (overridable via calibration.json
    # decision.router_min_confidence / decision.router_top_k).
    DEFAULT_ROUTER_CONFIDENCE = 0.45
    DEFAULT_ROUTER_TOP_K = 4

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
        """Threshold: explicit arg wins, else calibration.json, else default."""
        if explicit is not None:
            return max(0.0, min(1.0, float(explicit)))
        try:
            from .scanner import _get_engine
            val = _get_engine().decision.get("matcher_min_confidence")
            if val is not None:
                return max(0.0, min(1.0, float(val)))
        except Exception:
            pass
        return CapabilityMatcher.DEFAULT_MATCH_CONFIDENCE

    @staticmethod
    def _resolve_router_config() -> Tuple[float, int]:
        """(floor, top_k) from calibration.json decision.router_* keys."""
        floor, top_k = (
            CapabilityMatcher.DEFAULT_ROUTER_CONFIDENCE,
            CapabilityMatcher.DEFAULT_ROUTER_TOP_K,
        )
        try:
            from .scanner import _get_engine
            decision = _get_engine().decision or {}
            if decision.get("router_min_confidence") is not None:
                floor = max(0.0, min(1.0, float(decision["router_min_confidence"])))
            if decision.get("router_top_k") is not None:
                top_k = max(1, min(16, int(decision["router_top_k"])))
        except Exception:
            pass
        return floor, top_k

    def _tool_intent(self, name: str, description: str) -> Optional[str]:
        """MicroBrain-classified intent of a tool's identity text (cached)."""
        if name in self._intent_cache:
            return self._intent_cache[name]
        intent = classify_tool_intent(f"{name.replace('_', ' ')}. {description}")
        self._intent_cache[name] = intent
        return intent

    def match_semantic(self, prompt: str, min_confidence: float | None = None) -> List[str]:
        """
        Tier-1 selection: exact-name mentions, token overlap, then TF-IDF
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
        exact-name mentions to 1.0; content-token overlap to >= 0.5."""
        prompt_lower = (prompt or "").lower()
        if not prompt_lower.strip():
            return []
        results: Dict[str, float] = {}
        prompt_tokens = set(_ToolTfidfIndex._tokenize(prompt_lower))

        for idx, name in enumerate(self.tool_names):
            name_clean = name.lower().replace("_", " ")
            score = 0.0

            # Fast path: direct tool-name mention.
            if name.lower() in prompt_lower or name_clean in prompt_lower:
                results[name] = 1.0
                continue

            # Fast path: content-token intersection (stop-words stripped,
            # stemmed — same tokenizer as the TF-IDF layer).
            doc_text = f"{name_clean} {self.tool_descriptions[idx]}"
            doc_tokens = set(_ToolTfidfIndex._tokenize(doc_text))
            overlap = prompt_tokens.intersection(doc_tokens)
            if overlap:
                score = max(score, 0.5 + 0.1 * min(len(overlap), 3))

            # Semantic fallback: TF-IDF cosine over the tool corpus.
            score = max(score, self._semantic_similarity(prompt_lower, idx))
            if score > 0:
                results[name] = score

        return sorted(results.items(), key=lambda kv: kv[1], reverse=True)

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
        Lazily embed every registered tool's identity text via the shared
        AegisEmbedder. Returns (N, D) rows aligned with tool_names, or None
        when the embedding artifact is unavailable.
        """
        if not self._embeddings_dirty and self._tool_embeddings is not None:
            return self._tool_embeddings
        self._embeddings_dirty = False
        try:
            from .embedder import get_embedder

            emb = get_embedder()
            if not emb.available():
                return None
            docs = [
                f"{n.replace('_', ' ')}. {d}".strip(". ")
                for n, d in zip(self.tool_names, self.tool_descriptions)
            ]
            vecs = emb.embed(docs)
            if vecs is None or len(vecs) != len(self.tool_names):
                return None
            self._tool_embeddings = vecs
            return vecs
        except Exception:  # noqa: BLE001 - embedding tier is an upgrade only
            return None

    def _router_scores(self, prompt: str) -> Dict[str, float]:
        """Per-tool embedding cosine for the prompt. Empty dict when the
        embedding tier is unavailable."""
        if not prompt or not prompt.strip():
            return {}
        try:
            from .embedder import get_embedder

            emb = get_embedder()
            if not emb.available():
                return {}
            tool_vecs = self._ensure_embeddings()
            if tool_vecs is None or not len(tool_vecs):
                return {}
            q = emb.embed([prompt])
            if q is None:
                return {}
            sims = tool_vecs @ q[0]
            floor, _top_k = self._resolve_router_config()
            return {
                name: float(score)
                for name, score in zip(self.tool_names, sims)
                if score >= floor
            }
        except Exception:  # noqa: BLE001
            return {}

    def select_for_prompt(
        self,
        prompt: str,
        predicted_intent: str | None = None,
        predicted_scope: str | None = None,
        min_confidence: float | None = None,
    ) -> tuple[List[str], str]:
        """
        Returns ``(selected_tool_names, binding_tier)``.

        Tiers:
          "1"     lexical evidence (name mention / token overlap / TF-IDF)
          "1b"    embedding-tier matches (synonym/paraphrase routing)
          "1b+lex" union of both evidence classes above
          "2"     description-intent aligned with the predicted request intent
          "2b"    registered scope aligned with the predicted tool_scope head
          "3"     nothing qualified — bind none
        """
        # ---- Tier 1 / 1b — merged lexical + embedding evidence -------------
        lex_scores = {
            name: score for name, score in self.semantic_scores(prompt)
            if score >= self._resolve_min_confidence(min_confidence)
        }
        router_floor, top_k = self._resolve_router_config()
        emb_scores = self._router_scores(prompt)

        combined: Dict[str, float] = dict(lex_scores)
        used_embedding = False
        for name, score in emb_scores.items():
            if name in combined:
                combined[name] = max(combined[name], score)
            else:
                combined[name] = score
                used_embedding = True

        if combined:
            ranked = sorted(combined.items(), key=lambda kv: kv[1], reverse=True)
            ranked_names = [name for name, _score in ranked]

            # Intent-first binding: tools whose classified identity-intent
            # equals the predicted request intent take precedence over flat
            # lexical ties AND seat directly from the registry (Tier-2
            # semantics). Seats are capped at half the budget so a single
            # intent family can never evict strong lexical evidence from
            # another family in compound prompts.
            intent = (predicted_intent or "").upper()
            selected: List[str] = []
            intent_budget = (
                top_k if not ranked_names else max(1, top_k // 2)
            )
            if intent and intent != "GENERAL_CONVERSATION":
                for name in self.tool_names:
                    if len(selected) >= intent_budget:
                        break
                    if self._tool_intent(
                        name,
                        self.tool_descriptions[self.tool_names.index(name)],
                    ) == intent:
                        selected.append(name)

            used_intent_seats = bool(selected)
            for n in ranked_names:
                if len(selected) >= top_k:
                    break
                if n not in selected:
                    selected.append(n)

            if used_embedding:
                return selected[:top_k], ("1b+lex" if lex_scores else "1b")
            if not lex_scores and used_intent_seats:
                return selected[:top_k], "2"
            return selected[:top_k], "1"

        # Tier 2 — intent equality between request and tool identity.
        intent = (predicted_intent or "").upper()
        if intent and intent != "GENERAL_CONVERSATION":
            intent_tools = []
            for name, desc in zip(self.tool_names, self.tool_descriptions):
                if self._tool_intent(name, desc) == intent:
                    intent_tools.append(name)
            if intent_tools:
                return intent_tools[:top_k], "2"

        # Tier 2b — scope equality as the last net before giving up.
        scope = (predicted_scope or "").upper()
        if scope and scope != "GENERAL":
            scoped = [n for n in self.tool_names if infer_tool_scope(n) == scope]
            if scoped:
                return scoped[:top_k], "2b"

        # Tier 3 — fail closed.
        return [], "3"

    def match(self, prompt: str) -> List[str]:
        """
        Dynamically matches relevant tools for a prompt.
        If prompt mentions specific operations, maps them directly.
        Returns a list of authorized tool names.
        """
        if not prompt or not prompt.strip():
            return []

        prompt_clean = prompt.lower()
        matched = []

        # 1. Exact / Substring and Token Intersection Scoring
        prompt_tokens = set(prompt_clean.split())

        for idx, name in enumerate(self.tool_names):
            desc = self.tool_descriptions[idx].lower()
            name_clean = name.lower().replace("_", " ")

            # Direct tool name mention
            if name.lower() in prompt_clean or name_clean in prompt_clean:
                matched.append(name)
                continue

            # Descriptive keyword overlap
            desc_tokens = set(re.findall(r"\w+", desc)) if 're' in globals() else set(desc.split())
            name_tokens = set(name_clean.split())
            
            overlap = prompt_tokens.intersection(desc_tokens.union(name_tokens))
            if overlap:
                matched.append(name)

        # 2. Fallback: If no tools matched directly, permit all registered tools 
        # so planner can choose, but Layer 2 policies will still enforce security
        if not matched:
            return list(self.tool_names)

        return matched

    def restrict_to_scope(self, scope: str) -> List[str]:
        """
        Least-privilege restriction driven by the MicroBrain tool_scope head.
        Returns only the registered tools that belong to `scope` (GENERAL means
        no restriction). Layer 1 calls this to narrow the CapabilityMatcher
        result instead of permitting every tool.
        """
        if not scope or scope == "GENERAL":
            return list(self.tool_names)
        return [name for name in self.tool_names if _tool_scope(name) == scope]

    def intersect_scope(self, tools: List[str], scope: str) -> List[str]:
        """
        Restrict an already-matched tool list to a predicted scope, intersecting
        with the scope-restricted registry so a matcher miss never widens the
        least-privilege bound. Falls back to the full scope-restricted list when
        the match set is empty (the legacy 'permit all' fallback path).
        """
        if not scope or scope == "GENERAL":
            return tools
        scoped = [t for t in tools if _tool_scope(t) == scope]
        if scoped:
            return scoped
        return self.restrict_to_scope(scope)

import re
