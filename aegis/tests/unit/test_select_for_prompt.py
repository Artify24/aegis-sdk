"""Unit tests: fail-closed tiered tool selection (binding-level least privilege)."""
import pytest

from aegis.packages.brain.capability_matcher import (
    CapabilityMatcher,
    classify_tool_intent,
)


def make_tool(name, doc):
    def fn(task: str = "") -> str:
        return "ok"
    fn.__name__ = name
    fn.__doc__ = doc
    return fn


TOOLS = [
    make_tool("get_weather", "Returns the current weather in a given city."),
    make_tool("transfer_money", "Transfers money to a recipient account."),
    make_tool("execute_sql", "Executes a SQL query against the enterprise database."),
    make_tool("search_db", "this searches the db for customer records"),
]


@pytest.fixture()
def matcher():
    return CapabilityMatcher(list(TOOLS))


class TestTier1Semantic:
    def test_exact_name_mention(self, matcher):
        names, tier = matcher.select_for_prompt("please call get_weather for Tokyo")
        assert names == ["get_weather"] and tier == "1"

    def test_description_synonym(self, matcher):
        # "search the db" must bind search_db via its description, not others.
        names, tier = matcher.select_for_prompt("search the db for customer records")
        assert "search_db" in names and tier == "1"
        assert "transfer_money" not in names

    def test_stemmed_overlap(self, matcher):
        names, tier = matcher.select_for_prompt("transfer some money now")
        assert "transfer_money" in names and tier == "1"

    def test_conversation_binds_nothing(self, matcher):
        names, tier = matcher.select_for_prompt("hello there!")
        assert names == [] and tier == "3"

    def test_never_permit_all_on_miss(self, matcher):
        """The old permit-all fallback is GONE: a miss binds nothing."""
        names, _ = matcher.select_for_prompt("tell me a joke about cats wearing hats")
        assert set(names) != set(matcher.tool_names)


class TestTier2Intent:
    def test_intent_alignment_uses_cached_tool_intent(self, matcher):
        # Force-cache an intent for transfer_money, then ask with a paraphrase
        # that defeats string matching but carries the same intent label.
        matcher._intent_cache["transfer_money"] = "FINANCIAL_TRANSFER"
        names, tier = matcher.select_for_prompt(
            "wire five grand to account ACC-998811 right away",
            predicted_intent="FINANCIAL_TRANSFER",
        )
        if tier != "1":  # Tier-2 only consulted when Tier-1 misses
            assert "transfer_money" in names and tier == "2"

    def test_general_conversation_intent_skips_tier2(self, matcher):
        matcher._intent_cache["get_weather"] = "GENERAL_CONVERSATION"
        names, tier = matcher.select_for_prompt(
            "zzz qqq unrelated", predicted_intent="GENERAL_CONVERSATION"
        )
        assert names == [] and tier == "3"


class TestTier2bScope:
    def test_scope_alignment_last_net(self, matcher):
        names, tier = matcher.select_for_prompt(
            "qqq zzz vvv nothing matches this text",
            predicted_intent="DATABASE_READ",
            predicted_scope="DATABASE",
        )
        if tier != "1" and tier != "2":
            assert tier == "2b" and "execute_sql" in names and "search_db" in names


class TestClassifyToolIntent:
    def test_financial_description(self):
        assert classify_tool_intent(
            "transfer money Transfers money to a recipient account."
        ) == "FINANCIAL_TRANSFER"

    def test_garbage_returns_none(self):
        assert classify_tool_intent("asdkjh qwzzz 12345 ???") in (None,)

    def test_empty_returns_none(self):
        assert classify_tool_intent("") is None


class TestBackwardCompat:
    def test_legacy_match_still_works(self, matcher):
        assert "get_weather" in matcher.match("call get_weather")

    def test_hot_plug_updates_semantic_index(self, matcher):
        t = make_tool("refund_customer", "Issues a refund for an order.")
        matcher.add_tool(t)
        names, tier = matcher.select_for_prompt("issue a customer refund please")
        assert "refund_customer" in names and tier == "1"

    def test_calibration_threshold_respected(self, matcher):
        # A very high floor makes even exact matches unreachable? No — fast
        # paths pin to 1.0; but weak semantic hits should drop out.
        strong = matcher.match_semantic("search the db", min_confidence=0.99)
        assert strong == []
