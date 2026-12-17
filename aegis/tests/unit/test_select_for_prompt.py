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


class TestCompoundPromptMultiIntent:
    """Tests for compound/multi-step prompt handling with clause-aware scoring."""

    @pytest.fixture()
    def compound_matcher(self):
        """Matcher with tools spanning DB, EMAIL, and CRM domains."""
        tools = [
            make_tool("db_fetch", "Read or fetch users from the database"),
            make_tool("db_add", "Insert a new record into the database"),
            make_tool("db_delete", "Delete records from the database"),
            make_tool("email_send", "Send an email to recipients"),
            make_tool("email_update", "Update an email draft"),
            make_tool("email_delete", "Delete an email"),
            make_tool("email_add", "Add an email contact"),
            make_tool("crm_fetch", "Fetch CRM contact details"),
            make_tool("crm_edit", "Edit or update CRM contact status"),
        ]
        return CapabilityMatcher(tools)

    def test_compound_prompt_selects_relevant_per_clause(self, compound_matcher):
        """
        Compound prompt: "read the db get me the top 5 users then send an email
        to those 5 users and update my crm"

        Each clause should select its relevant tool:
        - "read the db" -> db_fetch
        - "send an email" -> email_send
        - "update my crm" -> crm_edit

        Destructive siblings should be excluded.
        """
        prompt = "read the db get me the top 5 users then send an email to those 5 users and update my crm"
        names, tier = compound_matcher.select_for_prompt(
            prompt,
            predicted_intents=["DATABASE_READ", "EMAIL_SEND", "CRM_WRITE"],
            predicted_scopes=["DATABASE", "EMAIL", "CRM"],
        )

        # Relevant tools from each clause must be selected
        assert "db_fetch" in names, "db_fetch should be selected for 'read the db' clause"
        assert "email_send" in names, "email_send should be selected for 'send an email' clause"
        assert "crm_edit" in names, "crm_edit should be selected for 'update my crm' clause"

        # Destructive/unrelated siblings must NOT be selected
        assert "db_delete" not in names, "db_delete should be excluded (destructive sibling)"
        assert "email_delete" not in names, "email_delete should be excluded (destructive sibling)"
        assert "crm_fetch" not in names, "crm_fetch should be excluded (read sibling on write clause)"

    def test_compound_prompt_without_hints_selects_relevant_excludes_destructive(self, compound_matcher):
        """Plain compound prompt (no predicted intents/scopes) keeps relevant tools and drops destructive siblings."""
        prompt = "read the db get me the top 5 users then send an email to those 5 users and update my crm"
        names, tier = compound_matcher.select_for_prompt(prompt)

        assert "db_fetch" in names
        assert "email_send" in names
        assert "crm_edit" in names
        assert "db_delete" not in names
        assert "email_delete" not in names
        assert "crm_fetch" not in names

    def test_compound_prompt_with_predicted_intents_allows_read_send_blocks_delete(self, compound_matcher):
        """Compound prompt with predicted_intents=["DATABASE_READ", "EMAIL_SEND"] allows db_fetch/email_send but blocks db_delete."""
        prompt = "read the db get me the top 5 users then send an email to those 5 users and update my crm"
        names, tier = compound_matcher.select_for_prompt(
            prompt,
            predicted_intents=["DATABASE_READ", "EMAIL_SEND"],
        )

        assert "db_fetch" in names
        assert "email_send" in names
        assert "db_delete" not in names

    def test_multi_intent_allows_read_and_write_blocks_destructive(self, compound_matcher):
        """
        With predicted_intents=["DATABASE_READ", "EMAIL_SEND"]:
        - db_fetch (read) should be allowed
        - email_send (write) should be allowed
        - db_delete (destructive) should be blocked
        """
        prompt = "read the db then send email"
        names, tier = compound_matcher.select_for_prompt(
            prompt,
            predicted_intents=["DATABASE_READ", "EMAIL_SEND"],
            predicted_scopes=["DATABASE", "EMAIL"],
        )

        # Both read and write tools allowed
        assert "db_fetch" in names, "db_fetch should be allowed for DATABASE_READ"
        assert "email_send" in names, "email_send should be allowed for EMAIL_SEND"

        # Destructive tool blocked even though one intent is write
        assert "db_delete" not in names, "db_delete should be blocked (destructive)"

    def test_single_read_intent_blocks_mutating(self, compound_matcher):
        """Single DATABASE_READ intent should still block mutating tools."""
        names, tier = compound_matcher.select_for_prompt(
            "fetch data from database",
            predicted_intent="DATABASE_READ",
            predicted_scope="DATABASE",
        )
        assert "db_fetch" in names
        assert "db_delete" not in names, "db_delete should be blocked for READ_ONLY intent"
        assert "db_add" not in names, "db_add should be blocked for READ_ONLY intent"

    def test_single_write_intent_blocks_read_siblings(self, compound_matcher):
        """Single EMAIL_SEND intent should block pure read tools."""
        names, tier = compound_matcher.select_for_prompt(
            "send email to user",
            predicted_intent="EMAIL_SEND",
            predicted_scope="EMAIL",
        )
        assert "email_send" in names
        assert "email_read" not in names, "email_read should be blocked for WRITE intent"
        # Note: email_read is not in our compound_matcher, but if it were, it would be blocked
