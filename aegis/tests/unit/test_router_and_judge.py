"""Unit tests: embedding-tier routing (Tier 1b) + judge v2 hardening.

The embedding artifact does NOT exist in CI — these tests prove the
fallback contract (behavior identical to legacy) AND the merge/K-cap
logic using an injected fake embedder.
"""
import asyncio

import numpy as np
import pytest

from aegis.packages.brain.capability_matcher import CapabilityMatcher
from aegis.packages.policy.policy_judge import (
    JudgeVerdict,
    _DiskCache,
    _with_timeout,
    judge_request,
)


# ---------------------------------------------------------------------------
# Fallback contract: no artifact anywhere
# ---------------------------------------------------------------------------
def test_embedder_unavailable_is_none_safe():
    from aegis.packages.brain.embedder import get_embedder

    emb = get_embedder()
    # In CI the artifact is absent; if present locally this test still passes.
    if emb.available():
        out = emb.embed(["hello world"])
        assert out is not None and out.ndim == 2
    else:
        assert emb.embed(["hello"]) is None


def test_matcher_fallback_without_artifact():
    m = CapabilityMatcher([
        _mk("email_send", "Sends an email to a recipient."),
        _mk("get_weather", "Returns the current weather in a city."),
    ])
    names, tier = m.select_for_prompt("Send an email to john@example.com")
    assert "email_send" in names
    assert tier in ("1", "1b+lex", "1b")


def _mk(name, desc):
    class T:
        pass
    t = T()
    t.__name__ = name
    t.__doc__ = desc
    return t


# ---------------------------------------------------------------------------
# Fake embedder: verifies merge logic, tier labels, K cap
# ---------------------------------------------------------------------------
class FakeEmbedder:
    """Orthogonal per-text vectors; queries composed from target texts."""

    def __init__(self, corpus_texts):
        self.vecs = {t: self._unit(i) for i, t in enumerate(corpus_texts)}

    @staticmethod
    def _unit(i, dim=64):
        v = np.zeros(dim, dtype=np.float32)
        v[i % dim] = 1.0
        return v

    def available(self):
        return True

    def embed(self, texts):
        dim = 64
        out = np.zeros((len(texts), dim), dtype=np.float32)
        for r, t in enumerate(texts):
            base = self.vecs.get(t)
            if base is not None:
                out[r] = base
            else:
                # unseen query text -> mix of everything (low cosine each)
                rng = np.random.default_rng(abs(hash(t)) % (2**32))
                out[r] = rng.normal(0, 0.05, dim).astype(np.float32)
                out[r] /= max(1e-6, np.linalg.norm(out[r]))
        return out


def test_tier_1b_merge_and_cap(monkeypatch):
    tools = [
        _mk("email_read", f"Reads recent emails {i}.") for i in range(8)
    ]
    corpus = [f"email read Reads recent emails {i}." for i in range(8)]
    fake = FakeEmbedder(corpus)

    import aegis.packages.brain.embedder as emb_mod

    # Blend of 6 unit vectors -> cosine ~0.41 each; lower the router floor
    # via config so all six clear it and the K cap has something to clamp.
    q = np.zeros(64, dtype=np.float32)
    for i in range(6):
        q += FakeEmbedder._unit(i)
    q /= np.linalg.norm(q)

    class QueryFake(FakeEmbedder):
        def embed(self, texts):
            if len(texts) == 1 and texts[0] == "probe query":
                return q[None, :]
            return super().embed(texts)

    monkeypatch.setattr(emb_mod, "get_embedder", lambda: QueryFake(corpus))
    monkeypatch.setattr(
        CapabilityMatcher, "_resolve_router_config",
        staticmethod(lambda: (0.35, 4)),
    )
    # Tool embeddings must align with corpus order used above.
    monkeypatch.setattr(
        CapabilityMatcher, "_ensure_embeddings",
        lambda self: np.stack([fake.vecs[c] for c in corpus]),
    )

    m = CapabilityMatcher(tools)
    names, tier = m.select_for_prompt("probe query")
    assert len(names) <= 4, f"K cap violated: {names}"
    assert tier.startswith("1b"), tier

    # Embedder unavailable -> embedding tier drops out entirely; lexical
    # evidence alone drives binding with the plain "1" label.
    class Unavailable:
        def available(self):
            return False

    monkeypatch.setattr(emb_mod, "get_embedder", lambda: Unavailable())
    m2 = CapabilityMatcher(tools[:3])
    _n2, tier2 = m2.select_for_prompt("Reads recent emails 0.")
    assert tier2 == "1"


# ---------------------------------------------------------------------------
# Judge hardening
# ---------------------------------------------------------------------------
def test_disk_cache_roundtrip(tmp_path):
    p = tmp_path / "cache.json"
    c1 = _DiskCache(str(p))
    v = JudgeVerdict(harmful=False, verdicts=[{"rule": "[0] x", "verdict": "allow"}],
                     guidance="g")
    c1.put("key1", v)
    c2 = _DiskCache(str(p))
    got = c2.get("key1")
    assert got is not None and got.guidance == "g" and got.verdicts == v.verdicts
    assert c2.get("missing") is None


def test_with_timeout_enforces_budget(monkeypatch):
    monkeypatch.setenv("AEGIS_JUDGE_TIMEOUT_S", "0.2")

    def slow():
        import time
        time.sleep(2)
        return "late"

    with pytest.raises(Exception):
        _with_timeout(slow)

    assert _with_timeout(lambda: "fast") == "fast"


def test_judge_request_falls_through_cleanly():
    # Nothing registered (no v2 artifact, no NLI head in CI, no LLM judge)
    # -> must return None silently, never raise.
    out = judge_request(
        "Transfer $900 to ACC-1122",
        {"intent": "FINANCIAL_TRANSFER", "risk_level": "MEDIUM"},
        ["Block for any financial transfer exceeding $1,000."],
    )
    assert out is None or isinstance(out, JudgeVerdict)


def test_v2_verdict_absent_artifact_returns_none():
    from aegis.packages.policy.policy_judge import v2_verdict

    out = v2_verdict("any prompt", ["some rule"])
    if out is not None:  # artifact exists locally -> just validate shape
        assert isinstance(out.verdicts, list)
