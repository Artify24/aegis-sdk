"""Unit tests: CapabilityMatcher tiered least-privilege routing + PolicyJudge hardening."""
import json
import pytest

from aegis.packages.brain.capability_matcher import CapabilityMatcher, apply_tool_category
from aegis.packages.policy.policy_judge import (
    JudgeVerdict,
    PolicyJudge,
    _DiskCache,
    _cache_key,
    _with_timeout,
    clear_policy_judge,
    judge_request,
    set_policy_judge,
)


def _mk(name, desc):
    class T:
        pass
    t = T()
    t.__name__ = name
    t.__doc__ = desc
    return t


# ---------------------------------------------------------------------------
# CapabilityMatcher least-privilege routing
# ---------------------------------------------------------------------------
def test_matcher_single_tool_isolation_blocks_sibling_verb_overlap():
    tools = [
        _mk("send_email", "Send an email message to a recipient."),
        _mk("transfer_money", "Send funds or transfer money to an account."),
        _mk("delete_database", "Delete a production database table."),
        _mk("search_web", "Search the web for public information."),
    ]
    m = CapabilityMatcher(tools)
    names, tier = m.select_for_prompt(
        "Send an email to Alice",
        predicted_intent="EMAIL_SEND",
        predicted_scope="EMAIL",
    )
    assert names == ["send_email"], f"Expected strict single tool, got {names}"
    assert tier == "1"


def test_matcher_chatter_binds_zero_tools():
    tools = [
        _mk("send_email", "Send an email message to a recipient."),
        _mk("transfer_money", "Transfer funds to an account."),
    ]
    m = CapabilityMatcher(tools)
    names, tier = m.select_for_prompt(
        "Hello! How are you doing today?",
        predicted_intent="GENERAL_CONVERSATION",
        predicted_scope="GENERAL",
    )
    assert names == []
    assert tier == "3"
    assert m.match("Hello! How are you doing today?") == []


def test_matcher_respects_explicit_tool_category_on_scope_filter():
    custom = _mk("notify_ops", "Notify operations team")
    apply_tool_category(custom, "EMAIL")
    other = _mk("ledger_post", "Post ledger entry")
    apply_tool_category(other, "FINANCE")
    m = CapabilityMatcher([custom, other])
    assert m.restrict_to_scope("EMAIL") == ["notify_ops"]
    assert m.intersect_scope(["notify_ops", "ledger_post"], "EMAIL") == ["notify_ops"]


def test_is_direct_tool_mention_uses_identifier_boundaries():
    m = CapabilityMatcher([_mk("eval", "Evaluate expression")])
    names, _ = m.select_for_prompt("Please review the asset revaluation report")
    assert "eval" not in names


# ---------------------------------------------------------------------------
# PolicyJudge hardening
# ---------------------------------------------------------------------------
def test_disk_cache_roundtrip_and_sha256_key(tmp_path):
    p = tmp_path / "cache.json"
    c1 = _DiskCache(str(p))
    v = JudgeVerdict(
        harmful=False,
        verdicts=[{"rule": "[0] x", "verdict": "allow", "reason": "ok"}],
        guidance="g",
    )
    k = _cache_key("Transfer $500", {"intent": "FINANCIAL_TRANSFER"}, ["[0] rule"])
    assert len(k) == 64  # deterministic SHA-256 hex
    c1.put(k, v)
    c2 = _DiskCache(str(p))
    got = c2.get(k)
    assert got is not None and got.guidance == "g" and got.verdicts == v.verdicts
    assert c2.get("missing") is None


def test_with_timeout_enforces_budget_without_hanging(monkeypatch):
    monkeypatch.setenv("AEGIS_JUDGE_TIMEOUT_S", "0.15")

    def slow():
        import time
        time.sleep(1.5)
        return "late"

    with pytest.raises(Exception):
        _with_timeout(slow)

    assert _with_timeout(lambda: "fast") == "fast"


def test_balanced_json_extraction_ignores_trailing_braces():
    class MockProvider:
        def generate(self, prompt: str) -> str:
            payload = json.dumps({
                "harmful": False,
                "harm_category": "",
                "verdicts": [{"rule": "[0] test", "verdict": "allow", "reason": "ok"}],
                "allowed_tools": [],
                "params": {},
                "guidance": "ok",
            })
            return f"Here is my response:\n{payload}\nNote: {{example}}"

    judge = PolicyJudge(MockProvider())
    v = judge.judge("hello", {"intent": "FINANCIAL_TRANSFER"}, ["[0] test"])
    assert v.harmful is False
    assert v.verdicts[0]["verdict"] == "allow"


def test_registered_policy_judge_takes_precedence(monkeypatch, tmp_path):
    monkeypatch.setenv("AEGIS_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("AEGIS_QWEN_JUDGE", raising=False)
    calls = []

    class CustomProvider:
        def chat(self, messages, max_tokens=1024):
            calls.append(messages)
            return json.dumps({
                "harmful": False,
                "harm_category": "",
                "verdicts": [{"rule": "[0] custom", "verdict": "block", "reason": "custom judge veto"}],
                "allowed_tools": [],
                "params": {},
                "guidance": "denied",
            })

    set_policy_judge(CustomProvider())
    try:
        out = judge_request(
            "Wire funds immediately",
            {"intent": "FINANCIAL_TRANSFER", "risk_level": "HIGH", "confidence": 0.9},
            ["[0] custom"],
        )
        assert out is not None
        assert calls
        assert out.verdicts[0]["verdict"] == "block"
    finally:
        clear_policy_judge()
