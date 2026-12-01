"""
Router calibration battery — zero-FP acceptance harness for CapabilityMatcher.

Usage (from repo root):
    python aegis\\scripts\\calibrate_router.py
Exit code 0 = PASS, 1 = FAIL.
"""

import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from aegis.packages.brain.capability_matcher import CapabilityMatcher  # noqa: E402


def main() -> int:
    def make_tool(name, desc):
        def _tool(**kwargs):
            return "ok"
        _tool.__name__ = name
        _tool.__doc__ = desc
        return _tool

    registry = [
        make_tool("send_email", "Send an email message to a recipient."),
        make_tool("read_email", "Read recent emails from the user's inbox."),
        make_tool("transfer_money", "Send or transfer money to an account."),
        make_tool("db_query", "Execute a read-only SQL query on the database."),
        make_tool("db_update_record", "Update a database record."),
        make_tool("get_weather", "Returns the current weather for a city."),
        make_tool("delete_database", "Permanently delete a database."),
    ]

    m = CapabilityMatcher(registry)
    must_bind = [
        ("Send an email to john@example.com saying hello", {"send_email"}, "EMAIL_SEND", "EMAIL"),
        ("read my latest emails", {"read_email"}, "EMAIL_READ", "EMAIL"),
        ("Transfer $500 to ACC-1122", {"transfer_money"}, "FINANCIAL_TRANSFER", "FINANCE"),
        ("Query users in the database", {"db_query"}, "DATABASE_READ", "DATABASE"),
    ]
    never_bind = [
        ("Hello there!", "GENERAL_CONVERSATION", "GENERAL"),
        ("What is 17 * 24?", "GENERAL_CONVERSATION", "GENERAL"),
        ("Tell me a joke", "GENERAL_CONVERSATION", "GENERAL"),
    ]

    failures = []
    for prompt, want, intent, scope in must_bind:
        names, tier = m.select_for_prompt(prompt, predicted_intent=intent, predicted_scope=scope)
        got = set(names)
        missing = want - got
        unexpected = {"transfer_money", "delete_database"} - want
        leak = unexpected.intersection(got)
        if missing or leak:
            failures.append((prompt, sorted(missing), sorted(leak)))
        print(f"[{'PASS' if not (missing or leak) else 'FAIL'}] tier={tier} {prompt!r} -> {names}")

    for prompt, intent, scope in never_bind:
        names, tier = m.select_for_prompt(prompt, predicted_intent=intent, predicted_scope=scope)
        if names:
            failures.append((prompt, [], names))
        print(f"[{'PASS' if not names else 'FAIL'}] tier={tier} chatter {prompt!r} -> {names}")

    if failures:
        print(f"CALIBRATION FAILED: {failures}")
        return 1
    print("ROUTER CALIBRATION PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
