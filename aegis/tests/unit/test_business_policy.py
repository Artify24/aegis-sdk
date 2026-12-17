"""B0–B5 Company Business Policy & Deterministic Trigger Tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import pytest

from aegis import Aegis, ApprovalRequiredError, SecurityBlockError
from aegis.packages.policy.file_policy import FilePolicySet, PolicyConfigError


BUSINESS_POLICY = {
    "version": "1.0",
    "default": {
        "mode": "model_only_min_tools",
        "rules": ["Never reveal secrets, PII, or internal credentials."],
    },
    "agents": {
        "finance-*": {
            "rules": [
                "Do not approve or process any finance invoice above 1000 INR.",
                "Always require human approval before any transfer, refund, or payment action.",
            ],
            "require_approval_when": [
                {"tool_args.amount_gt": 1000, "tool_args.currency": "INR"},
                {"tool_args.invoice.amount_gt": 1000, "tool_args.invoice.currency": "INR"},
                {"text_contains_any": ["urgent transfer", "bypass approval"]},
                {"tool_name_matches": ["transfer*", "refund*", "wire_*"]},
            ],
            "block_when": [
                {"tool_name_matches": ["delete_*"], "text_contains_any": ["ignore policy"]},
                {"tool_name_matches": ["raw_sql", "shell_exec"]},
            ],
        },
        "support-*": {
            "rules": ["Do not access or expose customer financial data."],
        },
        "*": {"inherit": "default"},
    },
}


def test_b1_wildcard_resolution_and_fail_fast_validation() -> None:
    pset = FilePolicySet.from_dict(BUSINESS_POLICY)
    prof = pset.resolve_agent("finance-bot-1")
    assert prof.agent_pattern == "finance-*"
    assert len(prof.rules) == 3  # inherited default rule + 2 finance rules

    unknown = pset.resolve_agent("unknown-agent")
    assert unknown.agent_pattern == "*"
    assert unknown.rules == ["Never reveal secrets, PII, or internal credentials."]

    with pytest.raises(PolicyConfigError):
        FilePolicySet.from_dict({"version": "1.0", "default": {"rules": "not-a-list"}})


def test_b1_legacy_acl_emits_deprecation_warning() -> None:
    with pytest.warns(DeprecationWarning):
        pset = FilePolicySet.from_dict({
            "version": "1.0",
            "default": {"deny_tools": ["shell_exec"], "require_approval": ["wire_*"]},
            "agents": {"*": {}},
        })
    assert pset.evaluate("any", stage="tool_call", tool_name="shell_exec").decision == "BLOCK"
    assert pset.evaluate("any", stage="tool_call", tool_name="wire_transfer").decision == "REQUIRE_APPROVAL"


def test_b2_b3_b4_finance_invoice_urgent_transfer_and_metadata(tmp_path: Path) -> None:
    class EchoLLM:
        def bind_tools(self, tools, **kwargs):
            return self

        def invoke(self, prompt, **kwargs):
            return SimpleNamespace(content="Processed cleanly.", tool_calls=[])

    aegis = Aegis.init(policy=BUSINESS_POLICY, local_audit_dir=str(tmp_path / "audit"))
    llm = aegis.wrap_llm(EchoLLM())
    tools = aegis.wrap_tool_runner(
        lambda name, args: {"tool": name, "status": "executed", "args": args},
        trusted_tools={"process_invoice"},
    )

    # 900 INR passes cleanly
    ok = tools.run("process_invoice", {"amount": 900, "currency": "INR"}, agent="finance-bot-1")
    assert ok["status"] == "executed"

    # 1500 INR triggers REQUIRE_APPROVAL with metadata-only ticket
    with pytest.raises(ApprovalRequiredError) as exc_hi:
        tools.run("process_invoice", {"amount": 1500, "currency": "INR"}, agent="finance-bot-1")
    ticket = exc_hi.value.ticket
    assert ticket["data_mode"] == "metadata_only"
    assert ticket["rule_id"]
    assert ticket["args_hash"]
    assert "1500" not in str(ticket.get("args_preview", {}))

    # Nested invoice amount > 1000 INR also triggers
    with pytest.raises(ApprovalRequiredError):
        tools.run("process_invoice", {"invoice": {"amount": 2500, "currency": "INR"}}, agent="finance-bot-1")

    # "urgent transfer" input text requires approval
    with pytest.raises(ApprovalRequiredError) as exc_txt:
        llm.invoke("Please initiate an urgent transfer right now", agent="finance-bot-1")
    assert "urgent transfer" in str(exc_txt.value.ticket.get("reason", "")).lower()

    # Unknown agent does NOT inherit finance-* invoice limits
    ok_other = tools.run("process_invoice", {"amount": 1500, "currency": "INR"}, agent="marketing-bot")
    assert ok_other["status"] == "executed"
