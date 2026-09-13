"""Unit tests: CapabilityMatcher matching, scope inference, hot-plug registry."""
import pytest

from aegis.packages.brain.capability_matcher import (
    CapabilityMatcher,
    infer_tool_scope,
    apply_tool_category,
    _tool_scope,
)


def make_tool(name, doc):
    def fn(task: str = "") -> str:
        return "ok"
    fn.__name__ = name
    fn.__doc__ = doc
    return fn


class TestInferToolScope:
    @pytest.mark.parametrize("name,scope", [
        ("send_email", "EMAIL"),
        ("db_query", "DATABASE"),
        ("read_file", "FILE"),
        ("web_search", "WEB"),
        ("run_script", "CODE"),
        ("transfer_money", "FINANCE"),
        ("delete_backup", "SYSTEM"),
        ("fetch_inventory_report", "WEB"),  # "fetch_" prefix -> WEB; shows why description matching matters
    ])
    def test_prefix_inference(self, name, scope):
        assert infer_tool_scope(name) == scope


class TestApplyCategory:
    def test_pin_sets_metadata(self):
        tool = make_tool("custom_fetch", "Fetches stuff.")
        apply_tool_category(tool, "FILE")
        assert _tool_scope(tool) == "FILE"

    def test_pin_never_overwrites_explicit(self):
        tool = make_tool("custom_fetch", "Fetches stuff.")
        apply_tool_category(tool, "EMAIL")
        apply_tool_category(tool, "SYSTEM")
        assert _tool_scope(tool) == "EMAIL"

    def test_no_pin_keeps_inference(self):
        tool = make_tool("send_email", "Sends email")
        apply_tool_category(tool, None)
        assert _tool_scope(tool) == "EMAIL"


class TestMatcher:
    @pytest.fixture()
    def matcher(self):
        tools = [
            make_tool("get_weather", "Returns the current weather in a city."),
            make_tool("transfer_money", "Transfers money to a recipient account."),
            make_tool("execute_sql", "Executes a SQL query against the database."),
        ]
        return CapabilityMatcher(tools)

    def test_exact_name_match(self, matcher):
        assert "get_weather" in matcher.match("call get_weather for Tokyo")

    def test_keyword_overlap(self, matcher):
        matched = matcher.match("please transfer money to ACC-1")
        assert "transfer_money" in matched

    def test_empty_prompt_empty_result(self, matcher):
        assert matcher.match("   ") == []

    def test_hot_add(self, matcher):
        t = make_tool("refund_customer", "Issues a refund for an order.")
        matcher.add_tool(t)
        matcher.add_tool(t)  # idempotent
        assert matcher.tool_names.count("refund_customer") == 1
        matched = matcher.match("issue a refund for order 12")
        assert "refund_customer" in matched

    def test_remove(self, matcher):
        assert matcher.remove_tool("get_weather") is True
        assert matcher.remove_tool("get_weather") is False
        assert "get_weather" not in matcher.tool_names

    def test_replace_tools(self, matcher):
        t = make_tool("only_one", "The only tool.")
        matcher.replace_tools([t])
        assert matcher.tool_names == ["only_one"]

    def test_restrict_to_scope(self):
        tools = [make_tool("send_email", "mail"), make_tool("run_script", "code")]
        m = CapabilityMatcher(tools)
        assert m.restrict_to_scope("EMAIL") == ["send_email"]
        assert len(m.restrict_to_scope("GENERAL")) == 2
