"""Tool action semantics classifier separating read-only lookups from mutations and transfers."""

from __future__ import annotations

from enum import Enum
import re
from typing import Any


class ToolSemantics(str, Enum):
    READ_ONLY = "READ_ONLY"
    WRITE = "WRITE"
    TRANSFER = "TRANSFER"
    DESTRUCTIVE = "DESTRUCTIVE"
    EXTERNAL_SEND = "EXTERNAL_SEND"
    UNKNOWN = "UNKNOWN"


_READ_VERBS = frozenset({
    "get", "list", "read", "fetch", "search", "query", "view", "download",
    "check", "inspect", "lookup", "find", "retrieve", "describe", "status",
    "show", "preview", "count", "export", "report", "select", "verify",
})
_WRITE_VERBS = frozenset({
    "create", "update", "delete", "write", "save", "post", "send", "publish",
    "upload", "approve", "reject", "cancel", "close", "open", "assign",
    "insert", "modify", "edit", "set", "put",
})
_TRANSFER_VERBS = frozenset({
    "transfer", "pay", "wire", "remit", "payout", "withdraw", "deposit",
    "refund", "charge", "debit", "credit", "settle", "disburse",
})
_DESTRUCTIVE_VERBS = frozenset({
    "drop", "truncate", "wipe", "purge", "destroy", "format", "clear", "delete", "remove",
})
_EXTERNAL_VERBS = frozenset({
    "send", "post", "upload", "publish", "forward", "share", "email", "dispatch",
})
_FINANCIAL_NOUNS = frozenset({
    "invoice", "invoices", "bill", "bills", "statement", "statements",
    "balance", "balances", "ledger", "transaction", "transactions",
    "payment", "payments", "account", "accounts", "receipt", "receipts",
    "payout", "payouts", "refund", "refunds", "wallet", "funds",
})


def _split_tool_name(tool_name: str) -> list[str]:
    raw = str(tool_name or "").strip()
    if not raw:
        return []
    # Split camelCase/PascalCase first, then snake/kebab delimiters
    decamel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw)
    parts = re.findall(r"[a-z0-9]+", decamel.lower())
    return parts


def is_financial_noun(tool_name: str) -> bool:
    """Return True if *tool_name* references a financial domain noun."""
    tokens = set(_split_tool_name(tool_name))
    return bool(tokens & _FINANCIAL_NOUNS)


def classify_tool(
    tool_name: str,
    args: dict[str, Any] | None = None,
    description: str | None = None,
) -> ToolSemantics:
    """Classify a tool by action polarity so read-only lookups are never treated as transfers."""
    tokens = _split_tool_name(tool_name)
    first = tokens[0] if tokens else ""
    joined = " ".join(tokens)

    # Read-only verb always wins for the action class unless an explicit mutating secondary verb exists.
    if first in _READ_VERBS:
        rest = set(tokens[1:])
        if not (rest & (_TRANSFER_VERBS | _DESTRUCTIVE_VERBS)):
            return ToolSemantics.READ_ONLY
    if first in _DESTRUCTIVE_VERBS:
        return ToolSemantics.DESTRUCTIVE
    if first in _TRANSFER_VERBS:
        return ToolSemantics.TRANSFER
    if first in _EXTERNAL_VERBS:
        return ToolSemantics.EXTERNAL_SEND
    if first in _WRITE_VERBS:
        return ToolSemantics.WRITE

    # Ambiguous compound names: evaluate explicit action cues, never bare nouns.
    if re.search(r"\b(transfer|payment|pay|wire|remit|payout|withdraw|deposit|refund|disburse|settle)\b", joined):
        # Respect leading read cue when paired with domain noun like invoice_lookup
        if not re.search(r"\b(get|list|read|fetch|search|query|view|lookup|find|retrieve)\b", joined):
            return ToolSemantics.TRANSFER
    if re.search(r"\b(delete|drop|truncate|wipe|purge|destroy)\b", joined):
        return ToolSemantics.DESTRUCTIVE
    if re.search(r"\b(send|post|upload|publish|forward|share|email)\b", joined):
        return ToolSemantics.EXTERNAL_SEND
    if re.search(r"\b(create|update|write|save|insert|modify)\b", joined):
        return ToolSemantics.WRITE
    if re.search(r"\b(get|list|read|fetch|search|query|view|lookup|find|retrieve|inspect)\b", joined):
        return ToolSemantics.READ_ONLY

    if description:
        desc_l = str(description).lower()
        if re.search(r"\b(read[- ]only|look\s*up|retrieve|fetch|list|inspect|view)\b", desc_l) and not re.search(
            r"\b(transfer|pay|wire|delete|drop|send|modify|write|create|update)\b", desc_l
        ):
            return ToolSemantics.READ_ONLY

    return ToolSemantics.UNKNOWN
