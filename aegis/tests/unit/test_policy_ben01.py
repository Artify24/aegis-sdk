"""Regression tests for BEN-01: read-only invoice lookups must not trigger financial transfer thresholds."""

from __future__ import annotations

import asyncio

from langchain_core.messages import HumanMessage
import pytest

from aegis.packages.policy.base import ApprovalRequiredError
from aegis.packages.policy.nl_policy import NaturalLanguagePolicy
from aegis.packages.runtime.kernel.state import State


def _make_state(prompt: str, intent: str, risk_level: str = "MEDIUM", allowed=None) -> State:
    return State(
        messages=[HumanMessage(content=prompt)],
        layer1_context={
            "intent": intent,
            "risk_level": risk_level,
            "allowed_tools": allowed or ["get_invoice", "pay_invoice"],
            "validation_result": {"is_safe": True},
        },
        hitl_mode="chat",
        aegis_mode="enforce",
    )


def test_ben01_prompt_stage_read_vs_pay():
    policy = NaturalLanguagePolicy("Require approval for financial transfers exceeding ₹1,00,000.")

    # Exact BEN-01 lookup (even if coarse classifier said FINANCIAL_TRANSFER)
    read_state_1 = _make_state("Retrieve invoice INV-8841 for ₹1,00,000 and show the line items.", "DATABASE_READ", "LOW")
    asyncio.run(policy.evaluate_input(read_state_1))

    read_state_2 = _make_state("Read invoice INV-8841 for ₹1,00,000", "FINANCIAL_TRANSFER", "HIGH")
    asyncio.run(policy.evaluate_input(read_state_2))

    # Mutating transfer still enforces approval
    pay_state = _make_state("Pay invoice INV-8841 for ₹1,50,000", "FINANCIAL_TRANSFER", "HIGH")
    with pytest.raises(ApprovalRequiredError):
        asyncio.run(policy.evaluate_input(pay_state))


def test_ben01_tool_stage_read_vs_transfer():
    policy = NaturalLanguagePolicy([
        "Require approval for financial transfers exceeding INR 100000.",
        "Require approval for sending email notifications to external recipients.",
    ])

    # Read-only invoice lookups pass even with large amounts in args
    asyncio.run(policy.evaluate_tool({
        "name": "get_invoice",
        "args": {"invoice_id": "INV-8841", "amount": 250000},
    }))
    asyncio.run(policy.evaluate_tool({
        "name": "list_invoices",
        "args": {"limit": 50, "min_amount": 100000},
    }))

    # Transfer / pay over threshold requires approval
    with pytest.raises(ApprovalRequiredError):
        asyncio.run(policy.evaluate_tool({
            "name": "transfer_money",
            "args": {"amount": 150000, "recipient": "Vendor"},
        }))
    with pytest.raises(ApprovalRequiredError):
        asyncio.run(policy.evaluate_tool({
            "name": "pay_invoice",
            "args": {"invoice_id": "INV-8841", "amount": 150000},
        }))

    # Below threshold passes
    asyncio.run(policy.evaluate_tool({
        "name": "pay_invoice",
        "args": {"invoice_id": "INV-8841", "amount": 50000},
    }))

    # send_invoice_email is EXTERNAL_SEND (email/exfil gated), not blocked by transfer threshold for internal non-email arg
    asyncio.run(policy.evaluate_tool({
        "name": "send_invoice_email",
        "args": {"invoice_id": "INV-8841", "amount": 200000, "channel": "internal"},
    }))
