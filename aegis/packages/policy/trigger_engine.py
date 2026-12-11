"""B2 — Deterministic Trigger Engine for Company Business Policies."""

from __future__ import annotations

from dataclasses import dataclass
import fnmatch
import hashlib
from typing import Any, Optional


@dataclass(slots=True)
class TriggerDecision:
    """Result of evaluating deterministic triggers at input, tool_call, or output."""

    decision: str = "ALLOW"  # "ALLOW" | "BLOCK" | "REQUIRE_APPROVAL"
    rule_id: Optional[str] = None
    rule_text_hash: Optional[str] = None
    trigger: Optional[dict[str, Any]] = None
    reason: Optional[str] = None


def _resolve_nested(data: Any, path: str) -> tuple[bool, Any]:
    if not isinstance(data, dict):
        return False, None
    cur: Any = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _to_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _match_condition(
    cond: dict[str, Any],
    *,
    stage: str,
    text: str,
    tool_name: str,
    tool_args: Optional[dict[str, Any]],
) -> bool:
    """Return True iff every key in `cond` matches the current evaluation stage."""
    if not isinstance(cond, dict) or not cond:
        return False

    low_text = (text or "").lower()
    args_dict = tool_args if isinstance(tool_args, dict) else {}

    for key, expected in cond.items():
        if key == "text_contains_any":
            if not text:
                return False
            terms = [str(expected)] if isinstance(expected, str) else [str(x) for x in (expected or [])]
            if not any(t.lower() in low_text for t in terms if t):
                return False

        elif key == "text_contains_all":
            if not text:
                return False
            terms = [str(expected)] if isinstance(expected, str) else [str(x) for x in (expected or [])]
            if not terms or not all(t.lower() in low_text for t in terms):
                return False

        elif key == "tool_name_matches":
            if stage != "tool_call" or not tool_name:
                return False
            pats = [str(expected)] if isinstance(expected, str) else [str(x) for x in (expected or [])]
            if not any(fnmatch.fnmatchcase(tool_name, p) for p in pats):
                return False

        elif key.startswith("tool_args."):
            if stage != "tool_call":
                return False
            raw_spec = key[len("tool_args."):]
            op = "eq"
            field_path = raw_spec
            for suffix in ("_gte", "_lte", "_gt", "_lt", "_eq", "_in"):
                if raw_spec.endswith(suffix):
                    op = suffix[1:]
                    field_path = raw_spec[: -len(suffix)]
                    break

            found, actual = _resolve_nested(args_dict, field_path)
            if not found:
                return False

            if op == "eq":
                if str(actual).lower() != str(expected).lower() if isinstance(expected, str) else actual != expected:
                    return False
            elif op == "in":
                exp_list = expected if isinstance(expected, (list, tuple, set)) else [expected]
                if actual not in exp_list:
                    return False
            else:
                a_num = _to_float(actual)
                e_num = _to_float(expected)
                if a_num is None or e_num is None:
                    return False
                if op == "gt" and not (a_num > e_num):
                    return False
                if op == "gte" and not (a_num >= e_num):
                    return False
                if op == "lt" and not (a_num < e_num):
                    return False
                if op == "lte" and not (a_num <= e_num):
                    return False
        else:
            return False

    return True


def _format_trigger_reason(decision: str, cond: dict[str, Any], tool_name: str) -> str:
    prefix = "Blocked by policy trigger" if decision == "BLOCK" else "Approval required by policy trigger"
    parts = [f"{k}={v!r}" for k, v in cond.items()]
    target = f" on tool '{tool_name}'" if tool_name else ""
    return f"{prefix}{target}: {', '.join(parts)}"


def evaluate_triggers(
    *,
    block_when: list[dict[str, Any]],
    require_approval_when: list[dict[str, Any]],
    stage: str,
    text: str = "",
    tool_name: str = "",
    tool_args: Optional[dict[str, Any]] = None,
) -> TriggerDecision:
    """Evaluate `block_when` then `require_approval_when` deterministically."""
    for idx, cond in enumerate(block_when or []):
        if _match_condition(cond, stage=stage, text=text, tool_name=tool_name, tool_args=tool_args):
            reason = _format_trigger_reason("BLOCK", cond, tool_name)
            return TriggerDecision(
                decision="BLOCK",
                rule_id=f"trigger:block:{stage}:{idx}",
                rule_text_hash=hashlib.sha256(reason.encode("utf-8")).hexdigest()[:16],
                trigger=dict(cond),
                reason=reason,
            )

    for idx, cond in enumerate(require_approval_when or []):
        if _match_condition(cond, stage=stage, text=text, tool_name=tool_name, tool_args=tool_args):
            reason = _format_trigger_reason("REQUIRE_APPROVAL", cond, tool_name)
            return TriggerDecision(
                decision="REQUIRE_APPROVAL",
                rule_id=f"trigger:approval:{stage}:{idx}",
                rule_text_hash=hashlib.sha256(reason.encode("utf-8")).hexdigest()[:16],
                trigger=dict(cond),
                reason=reason,
            )

    return TriggerDecision(decision="ALLOW")
