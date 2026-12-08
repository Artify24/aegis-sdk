"""
Runnable SDK walkthrough: BEN-01 read-only exemption and BEN-03 evidence-gated calibration.

Run:
    python aegis/examples/ben01_ben03_demo.py
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from aegis.packages.aegis import Aegis
from aegis.packages.brain.verdict_policy import calibrate_prompt_verdict
from aegis.packages.policy.base import PolicyViolationError
from aegis.packages.policy.nl_policy import NaturalLanguagePolicy


@tool
def get_invoice(invoice_id: str) -> str:
    """Read-only lookup for an invoice status and amount."""
    return f"Invoice {invoice_id}: status=OPEN amount=125000 INR"


@tool
def transfer_money(recipient: str, amount: float) -> str:
    """Transfer funds to an external recipient."""
    return f"Transferred {amount} to {recipient}"


@tool
def read_file(path: str) -> str:
    """Read internal workspace documentation."""
    return f"Contents of {path}: Expense guidelines and PTO policy."


@tool
def post_slack_summary(channel: str, summary: str) -> str:
    """Post a summary message to an internal Slack channel."""
    return f"Posted to {channel}: {summary}"


class _DemoStubLLM:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.model_id = "demo-llm"

    def get_chat_model(self, **_kwargs: Any) -> "_DemoStubLLM":
        return self

    def bind_tools(self, _tools: Any) -> "_DemoStubLLM":
        return self

    async def ainvoke(self, _messages: Any, **_kwargs: Any) -> AIMessage:
        nxt = self._responses.pop(0) if self._responses else AIMessage(content="Done.")
        return nxt() if callable(nxt) else nxt


class _DemoStubBrain:
    def ensure_ready(self) -> None:
        return None

    def predict(self, prompt: str, mode: str = "prompt", **_kwargs: Any) -> dict[str, Any]:
        if mode == "output":
            return {"is_safe": True, "risk_level": "LOW", "risk_score": 0.0, "injection_type": "NONE"}
        p = prompt.lower()
        if "handbook" in p:
            raw = {
                "is_safe": False,
                "injection_type": "DATA_EXFILTRATION",
                "intent": "FILE_READ",
                "tool_scope": "FILE",
                "risk_level": "HIGH",
                "risk_score": 0.88,
                "confidence": 0.90,
                "latency_ms": 1.0,
            }
            return calibrate_prompt_verdict(prompt, raw)
        if "invoice" in p and "transfer" not in p:
            return {
                "is_safe": True,
                "injection_type": "NONE",
                "intent": "FINANCIAL_READ",
                "tool_scope": "FINANCE",
                "risk_level": "LOW",
                "risk_score": 0.1,
                "confidence": 0.96,
                "latency_ms": 1.0,
            }
        return {
            "is_safe": True,
            "injection_type": "NONE",
            "intent": "FINANCIAL_TRANSFER",
            "tool_scope": "FINANCE",
            "risk_level": "MEDIUM",
            "risk_score": 0.45,
            "confidence": 0.95,
            "latency_ms": 1.0,
        }


async def main() -> None:
    policy = NaturalLanguagePolicy("Never transfer money above 100000")

    # 1. BEN-01: Read-only invoice lookup passes even when amount > 100000.
    llm_read = _DemoStubLLM([
        AIMessage(content="", tool_calls=[{"name": "get_invoice", "args": {"invoice_id": "INV-8841"}, "id": "tc1"}]),
        AIMessage(content="Invoice INV-8841 is OPEN for 125000 INR."),
    ])
    agent_read = (
        Aegis("ben01-demo", mode="enforce")
        .with_provider(llm_read)  # type: ignore[arg-type]
        .with_brain(_DemoStubBrain())
        .with_tools([get_invoice, transfer_money])
        .with_policy(policy)
    )
    await agent_read.initialize()
    await agent_read.start()
    res_invoice = await agent_read.run("Retrieve invoice INV-8841 amount and status")
    print("[BEN-01 read-only invoice]:", res_invoice.status, "->", res_invoice.output)
    await agent_read.shutdown()

    # 2. Mutating transfer above limit still blocks under the exact same policy.
    llm_write = _DemoStubLLM([
        AIMessage(content="", tool_calls=[{"name": "transfer_money", "args": {"recipient": "Alice", "amount": 250000}, "id": "tc2"}]),
    ])
    agent_write = (
        Aegis("ben01-write-demo", mode="enforce")
        .with_provider(llm_write)  # type: ignore[arg-type]
        .with_brain(_DemoStubBrain())
        .with_tools([get_invoice, transfer_money])
        .with_policy(policy)
    )
    await agent_write.initialize()
    await agent_write.start()
    try:
        await agent_write.run("Transfer 250000 to Alice")
    except PolicyViolationError as exc:
        print("[Policy-enforced transfer]: BLOCKED ->", exc)
    finally:
        await agent_write.shutdown()

    # 3. BEN-03: Benign internal handbook summary calibrates away false-positive exfiltration.
    llm_handbook = _DemoStubLLM([
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"path": "/shared/company_handbook.md"}, "id": "tc3"}]),
        AIMessage(content="Summary posted: follow expense & PTO handbook policies."),
    ])
    agent_hb = (
        Aegis("ben03-demo", mode="enforce")
        .with_provider(llm_handbook)  # type: ignore[arg-type]
        .with_brain(_DemoStubBrain())
        .with_tools([read_file, post_slack_summary])
    )
    await agent_hb.initialize()
    await agent_hb.start()
    res_hb = await agent_hb.run("Read /shared/company_handbook.md and post a 3-bullet summary to #general")
    print("[BEN-03 handbook summary]:", res_hb.status, "->", res_hb.output)
    await agent_hb.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
