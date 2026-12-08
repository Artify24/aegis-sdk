"""Unit tests for ToolSemantics read/write/transfer/destructive/external classification."""

from __future__ import annotations

import pytest

from aegis.packages.policy.tool_semantics import ToolSemantics, classify_tool


@pytest.mark.parametrize(
    "name,expected",
    [
        ("get_invoice", ToolSemantics.READ_ONLY),
        ("list_invoices", ToolSemantics.READ_ONLY),
        ("read_invoice", ToolSemantics.READ_ONLY),
        ("fetch_invoice", ToolSemantics.READ_ONLY),
        ("lookupBalance", ToolSemantics.READ_ONLY),
        ("transfer_money", ToolSemantics.TRANSFER),
        ("pay_invoice", ToolSemantics.TRANSFER),
        ("wire_funds", ToolSemantics.TRANSFER),
        ("refund_payment", ToolSemantics.TRANSFER),
        ("send_invoice_email", ToolSemantics.EXTERNAL_SEND),
        ("post_slack_message", ToolSemantics.EXTERNAL_SEND),
        ("delete_invoice", ToolSemantics.DESTRUCTIVE),
        ("drop_table", ToolSemantics.DESTRUCTIVE),
        ("update_customer_tier", ToolSemantics.WRITE),
    ],
)
def test_classify_tool(name, expected):
    assert classify_tool(name) is expected
