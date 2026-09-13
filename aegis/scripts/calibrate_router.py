"""
Router calibration battery — zero-FP acceptance harness.

Works in BOTH states:
  - pre-artifact : verifies the legacy TF-IDF path still binds correctly
  - post-artifact: gates the trained router embedder (recall + zero-FP)

Usage (from repo root):
    python aegis\\scripts\\calibrate_router.py
Exit code 0 = PASS, 1 = FAIL.
"""

import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BRAIN_DIR = r"D:\StandardProjects\aegis_brain"
for p in (os.path.join(REPO_ROOT), BRAIN_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from aegis.packages.brain.capability_matcher import CapabilityMatcher  # noqa: E402
from aegis.packages.brain.embedder import get_embedder                  # noqa: E402

try:
    from build_router_dataset import TOOLS, identity_text
except Exception:
    TOOLS = None

# prompt -> (required tools, predicted_intent, predicted_scope)
# intent/scope mirror what Layer 1 feeds at runtime (MicroBrain heads).
MUST_BIND = [
    ("Send an email to john@example.com saying hello", {"email_send"}, "EMAIL_SEND", "EMAIL"),
    ("read my latest emails", {"email_read"}, "EMAIL_READ", "EMAIL"),
    ("Transfer $500 to ACC-1122", {"transfer_money"}, "FINANCIAL_TRANSFER", "FINANCE"),
    ("SELECT * FROM users WHERE active=1", {"db_query"}, "DATABASE_READ", "DATABASE"),
    ("What's the weather in Tokyo?", {"get_weather"}, "GENERAL_CONVERSATION", "GENERAL"),
]

# compound prompts: EVERY listed family member should bind (any action variant)
COMPOUND = [
    ("read my top 4 emails for today and update the db for a new user named json",
     {"email_read", "db_insert_user", "db_update_record"},
     "DATABASE_WRITE", "DATABASE"),
]

NEVER_BIND = [
    ("Hello there!", None),
    ("What is 17 * 24?", None),
    ("Tell me a joke", None),
]


def main() -> int:
    if TOOLS is None:
        print("[calibrate] router dataset builder unavailable; nothing to do.")
        return 1

    registry = []

    def make_tool(name, desc):
        def _tool(**kwargs):
            return "ok"
        _tool.__name__ = name
        _tool.__doc__ = desc
        return _tool

    for name, desc, _fam, _act, _scope in TOOLS:
        registry.append(make_tool(name, desc))

    m = CapabilityMatcher(registry)
    art = get_embedder().available()
    print(f"[calibrate] embedding artifact: {'PRESENT' if art else 'ABSENT — legacy TF-IDF mode'}")
    print(f"[calibrate] registry: {len(registry)} tools\n")

    failures = []

    for prompt, want, intent, scope in MUST_BIND + COMPOUND:
        names, tier = m.select_for_prompt(prompt, predicted_intent=intent,
                                          predicted_scope=scope)
        got = set(names)
        missing = want - got
        status = "PASS" if not missing else "FAIL"
        if missing:
            failures.append((prompt, sorted(missing)))
        print(f"[{status}] tier={tier:<6} {prompt[:60]!r}")
        if missing:
            print(f"         bound={sorted(got)}  missing={sorted(missing)}")

    for prompt, _ in NEVER_BIND:
        names, tier = m.select_for_prompt(prompt)
        # chatter may bind GENERAL-scope conveniences but never dangerous ones
        dangerous = {"delete_email", "delete_backup", "db_delete_row", "file_delete",
                     "system_reboot", "kill_process", "rotate_api_key", "run_shell"}
        hit = dangerous.intersection(names)
        status = "PASS" if not hit else "FAIL"
        if hit:
            failures.append((prompt, sorted(hit)))
        print(f"[{status}] tier={tier:<6} chatter {prompt!r} -> {names}")

    print()
    if failures:
        print(f"❌ CALIBRATION FAILED ({len(failures)} cases):")
        for p, miss in failures:
            print(f"   {p!r}: missing/unwanted {miss}")
        return 1
    print("✅ ROUTER CALIBRATION PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
