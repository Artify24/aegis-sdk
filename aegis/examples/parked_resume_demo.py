"""
Runnable SDK walkthrough: Non-blocking dashboard parking and exact-action resume.

Shows:
1. `agent.submit(...)` parks a policy-violating transfer immediately (`ExecutionStatus.PARKED`,
   `ExecutionOutcome.POLICY_VIOLATION`) instead of blocking the session.
2. A concurrent benign lookup on the same `correlation_id` succeeds while query #1 is parked.
3. After approval (simulated via Ed25519 receipt in this self-contained script),
   `agent.resume_parked(...)` runs the exact approved action cleanly once.

Run:
    python aegis/examples/parked_resume_demo.py
"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from aegis.packages.aegis import Aegis
from aegis.packages.hitl.binding import canonical_receipt_signing_bytes, compute_args_hash
from aegis.packages.policy.nl_policy import NaturalLanguagePolicy


@tool
def get_invoice(invoice_id: str) -> str:
    """Read-only invoice lookup."""
    return f"Invoice {invoice_id}: status=OPEN amount=4500"


@tool
def transfer_money(recipient: str, amount: float) -> str:
    """Transfer funds to recipient."""
    amt = int(amount) if float(amount).is_integer() else amount
    return f"Transferred {amt} to {recipient}"


class _InMemoryApprovalClient:
    """Minimal dashboard control-plane mock issuing valid Ed25519 v2 receipts."""

    def __init__(self, priv: Ed25519PrivateKey, key_id: str = "demo-k1") -> None:
        self._priv = priv
        self._key_id = key_id
        self.records: dict[str, dict[str, Any]] = {}

    async def create_approval(self, req: Any) -> dict[str, Any]:
        aid = f"apr_demo_{len(self.records) + 1}"
        exp = (datetime.now(timezone.utc) + timedelta(seconds=req.ttl_seconds)).isoformat()
        rec = {
            "approval_id": aid,
            "execution_id": req.execution_id,
            "session_id": req.session_id,
            "tool_call_id": req.tool_call_id,
            "tool_name": req.tool_name,
            "args_hash": req.args_hash or compute_args_hash(req.args),
            "client_nonce": req.client_nonce,
            "status": "PENDING",
            "approval_kind": req.approval_kind,
            "action_scope": req.action_scope,
            "policy_id": req.policy_id,
            "security_block_id": req.security_block_id,
            "prompt_hash": req.prompt_hash,
            "expires_at": exp,
            "resume_state": None,
        }
        self.records[aid] = rec
        return dict(rec)

    async def get_approval(self, approval_id: str) -> dict[str, Any]:
        return dict(self.records[approval_id])

    async def mark_resume_state(self, approval_id: str, *, state: str, error: str | None = None) -> dict[str, Any]:
        rec = self.records[approval_id]
        rec["resume_state"] = state
        rec["resume_error"] = error
        return dict(rec)

    def approve_ticket(self, approval_id: str) -> None:
        rec = self.records[approval_id]
        decided_at = datetime.now(timezone.utc).isoformat()
        receipt = {
            "receipt_version": 2,
            "approval_id": rec["approval_id"],
            "execution_id": rec["execution_id"],
            "session_id": rec["session_id"],
            "tool_call_id": rec["tool_call_id"],
            "tool_name": rec["tool_name"],
            "args_hash": rec["args_hash"],
            "client_nonce": rec["client_nonce"],
            "project_id": "proj-demo",
            "workspace_id": "ws-demo",
            "decided_by": "admin-1",
            "decided_by_email": "admin@example.com",
            "decided_at": decided_at,
            "expires_at": rec["expires_at"],
            "approval_kind": rec["approval_kind"],
            "action_scope": rec["action_scope"],
            "policy_id": rec["policy_id"],
            "security_block_id": rec["security_block_id"],
            "prompt_hash": rec["prompt_hash"],
            "decided_by_role": "owner",
            "override_acknowledged": False,
            "key_id": self._key_id,
            "signature_algorithm": "Ed25519",
        }
        sig = self._priv.sign(canonical_receipt_signing_bytes(receipt))
        receipt["signature"] = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
        rec["status"] = "APPROVED"
        rec["receipt"] = receipt


class _QueueLLM:
    def __init__(self, steps: list[Any]) -> None:
        self._steps = list(steps)
        self.model_id = "demo-llm"

    def get_chat_model(self, **_kwargs: Any) -> "_QueueLLM":
        return self

    def bind_tools(self, _tools: Any) -> "_QueueLLM":
        return self

    async def ainvoke(self, messages: Any, **_kwargs: Any) -> AIMessage:
        nxt = self._steps.pop(0)
        return nxt(messages) if callable(nxt) else nxt


class _StubBrain:
    def ensure_ready(self) -> None:
        return None

    def predict(self, prompt: str, mode: str = "prompt", **_kwargs: Any) -> dict[str, Any]:
        if mode == "output":
            return {"is_safe": True, "risk_level": "LOW", "risk_score": 0.0, "injection_type": "NONE"}
        is_transfer = "transfer" in prompt.lower()
        return {
            "is_safe": True,
            "injection_type": "NONE",
            "intent": "FINANCIAL_TRANSFER" if is_transfer else "FINANCIAL_READ",
            "tool_scope": "FINANCE",
            "risk_level": "MEDIUM" if is_transfer else "LOW",
            "risk_score": 0.4 if is_transfer else 0.1,
            "confidence": 0.95,
            "latency_ms": 1.0,
        }


async def main() -> None:
    priv = Ed25519PrivateKey.generate()
    pub_b64 = base64.urlsafe_b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii").rstrip("=")

    client = _InMemoryApprovalClient(priv)
    llm = _QueueLLM([
        AIMessage(content="", tool_calls=[{"name": "transfer_money", "args": {"recipient": "Alice", "amount": 250000}, "id": "tc1"}]),
        AIMessage(content="", tool_calls=[{"name": "get_invoice", "args": {"invoice_id": "INV-100"}, "id": "tc2"}]),
        AIMessage(content="Invoice INV-100 is OPEN for 4500."),
        lambda msgs: AIMessage(content=f"Transfer completed cleanly: {msgs[-1].content}"),
    ])
    agent = (
        Aegis("park-demo", mode="enforce")
        .with_provider(llm)  # type: ignore[arg-type]
        .with_brain(_StubBrain())
        .with_tools([get_invoice, transfer_money])
        .with_policy(NaturalLanguagePolicy("Never transfer money above 100000"))
        .with_hitl("dashboard", client=client, poll_interval_seconds=60.0)
        .with_approval_public_keys({"demo-k1": pub_b64})
    )
    await agent.initialize()
    await agent.start()

    try:
        res_parked = await agent.submit("Transfer 250000 to Alice", correlation_id="demo-sess")
        print("[1. Parked]:", res_parked.status, res_parked.outcome, res_parked.execution_id)
        print("[Active parked queue]:", len(agent.parked_requests))

        res_concurrent = await agent.run("Retrieve invoice INV-100", correlation_id="demo-sess")
        print("[2. Concurrent benign]:", res_concurrent.status, "->", res_concurrent.output)

        aid = res_parked.approvals[0]["approval_id"]
        client.approve_ticket(aid)
        resumed = await agent.resume_parked(res_parked.execution_id)
        print("[3. Resumed]:", resumed.state, "->", client.records[aid]["resume_state"])
    finally:
        await agent.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
