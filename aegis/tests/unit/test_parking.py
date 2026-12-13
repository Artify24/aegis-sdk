"""Phase 5 unit tests: Non-blocking parked executions, isolated session lanes, encrypted ledger."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
import pytest

from aegis.packages.aegis import Aegis
from aegis.packages.hitl.binding import (
    SIGNED_RECEIPT_FIELDS,
    canonical_receipt_signing_bytes,
    compute_args_hash,
)
from aegis.packages.hitl.parked import (
    FileParkedLedger,
    InMemoryParkedLedger,
    ParkedAction,
    ParkedBatch,
)
from aegis.packages.models import ApprovalKind, BlockKind, ExecutionOutcome, ParkedState
from aegis.packages.observability.models import ExecutionStatus
from aegis.packages.policy.nl_policy import NaturalLanguagePolicy


class _MemoryExecutionStore:
    def __init__(self) -> None:
        self._reports: dict[str, Any] = {}

    def save(self, report: Any) -> None:
        self._reports[report.context.execution_id] = report

    async def save_and_wait(self, report: Any) -> bool:
        self.save(report)
        return True

    def load(self, execution_id: str) -> Any | None:
        return self._reports.get(execution_id)
from aegis.packages.runtime.nodes.executor import ExecutorNode
from aegis.packages.runtime.parking import ExecutionParked, ResumeWorker
from aegis.packages.runtime.transcript import SessionTranscript


def _make_keypair() -> tuple[Ed25519PrivateKey, str, dict[str, str]]:
    priv = Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    import base64
    pub_b64 = base64.urlsafe_b64encode(pub_raw).decode("ascii").rstrip("=")
    return priv, "test-k1", {"test-k1": pub_b64}


def _sign_record(
    priv: Ed25519PrivateKey,
    key_id: str,
    *,
    approval_id: str,
    execution_id: str,
    session_id: str,
    tool_call_id: str,
    tool_name: str,
    args: dict[str, Any],
    client_nonce: str,
    approval_kind: str = "TOOL_APPROVAL",
    action_scope: str = "TOOL",
    override_acknowledged: bool = False,
) -> dict[str, Any]:
    import base64
    now = datetime.now(timezone.utc)
    exp = now + timedelta(seconds=120)
    args_hash = compute_args_hash(tool_name, args)
    receipt: dict[str, Any] = {
        "approval_id": approval_id,
        "execution_id": execution_id,
        "project_id": "proj-1",
        "workspace_id": "ws-1",
        "session_id": session_id,
        "tool_call_id": tool_call_id,
        "tool_name": tool_name,
        "args_hash": args_hash,
        "client_nonce": client_nonce,
        "decided_by": "admin-user",
        "decided_at": now.isoformat(),
        "expires_at": exp.isoformat(),
        "key_id": key_id,
        "signature_algorithm": "Ed25519",
        "approval_kind": approval_kind,
        "action_scope": action_scope,
        "override_acknowledged": override_acknowledged,
    }
    signing_bytes = canonical_receipt_signing_bytes({f: receipt[f] for f in SIGNED_RECEIPT_FIELDS})
    sig = priv.sign(signing_bytes)
    receipt["signature"] = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return {
        **receipt,
        "status": "APPROVED",
        "receipt": receipt,
    }


class _NonBlockingClient:
    def __init__(self, public_keys: dict[str, str], priv: Ed25519PrivateKey, key_id: str) -> None:
        self.approval_public_keys = dict(public_keys)
        self.priv = priv
        self.key_id = key_id
        self.created: list[dict[str, Any]] = []
        self.records: dict[str, dict[str, Any]] = {}
        self.cancelled: list[str] = []
        self.resume_states: list[tuple[str, str]] = []

    def set_approval_public_keys(self, keys: dict[str, str]) -> None:
        self.approval_public_keys = dict(keys)

    async def create_batch(self, tickets: list[Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for idx, t in enumerate(tickets):
            appr_id = f"apr_{idx}_{uuid.uuid4().hex[:8]}"
            payload = t.to_payload()
            rec = {
                **payload,
                "approval_id": appr_id,
                "status": "PENDING",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=t.ttl_seconds)).isoformat(),
            }
            self.created.append(rec)
            self.records[appr_id] = rec
            out.append(rec)
        return out

    async def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        return self.records.get(approval_id)

    async def cancel_approval(self, approval_id: str, reason: str = "") -> dict[str, Any]:
        self.cancelled.append(approval_id)
        if approval_id in self.records:
            self.records[approval_id]["status"] = "CANCELLED"
        return {"approval_id": approval_id, "status": "CANCELLED"}

    async def cancel_session(self, session_id: str, reason: str = "") -> dict[str, Any]:
        return {"cancelled": 0}

    async def mark_resume_state(self, approval_id: str, *, state: str, error: str | None = None) -> None:
        self.resume_states.append((approval_id, state))


class _ScriptedLLM:
    def __init__(self, responses: list[AIMessage]) -> None:
        self._responses = list(responses)
        self.calls: list[Any] = []
        self.model_id = "mock-gpt-4o-mini"

    def get_chat_model(self, **_kwargs: Any) -> "_ScriptedLLM":
        return self

    def bind_tools(self, _tools: Any) -> "_ScriptedLLM":
        return self

    async def ainvoke(self, messages: Any, **_kwargs: Any) -> AIMessage:
        self.calls.append(messages)
        if not self._responses:
            return AIMessage(content="Done.")
        return self._responses.pop(0)


class _DummyHook:
    def __init__(self, gated_tool: str) -> None:
        self.gated_tool = gated_tool

    async def before_tool(self, payload: dict[str, Any]) -> None:
        if payload.get("name") == self.gated_tool:
            from aegis.packages.policy.base import ApprovalRequiredError
            raise ApprovalRequiredError(f"{self.gated_tool} requires approval")


@pytest.mark.asyncio
async def test_executor_parks_batch_before_running_safe_sibling() -> None:
    priv, kid, pub_keys = _make_keypair()
    client = _NonBlockingClient(pub_keys, priv, kid)
    ledger = InMemoryParkedLedger()
    executed: list[str] = []

    @tool
    def safe_lookup(q: str) -> str:
        """Read-only lookup."""
        executed.append(f"safe:{q}")
        return f"found:{q}"

    @tool
    def pay_invoice(invoice_id: str, amount: float) -> str:
        """Mutating transfer."""
        executed.append(f"pay:{invoice_id}:{amount}")
        return "paid"

    executor = ExecutorNode(
        tools=[safe_lookup, pay_invoice],
        hook_manager=_DummyHook("pay_invoice"),  # type: ignore[arg-type]
        hitl_mode="dashboard",
        approval_client=client,
        approval_public_keys=pub_keys,
        parking_enabled=True,
        parked_ledger=ledger,
    )

    msg = AIMessage(
        content="",
        tool_calls=[
            {"name": "safe_lookup", "args": {"q": "INV-1"}, "id": "tc_safe"},
            {"name": "pay_invoice", "args": {"invoice_id": "INV-1", "amount": 50000}, "id": "tc_pay"},
        ],
    )
    state = {
        "messages": [msg],
        "layer1_context": {
            "intent": "GENERAL_CONVERSATION",
            "allowed_tools": ["safe_lookup", "pay_invoice"],
            "risk_level": "LOW",
            "risk_score": 0.1,
            "original_prompt": "Look up INV-1 and pay 50000",
        },
        "execution_id": "exec-park-1",
    }

    with pytest.raises(ExecutionParked) as exc_info:
        await executor(state, config={"configurable": {"thread_id": "sess-1:exec-park-1"}})

    assert executed == [], "Safe sibling must NOT execute before parked gate settles"
    assert len(client.created) == 1
    assert client.created[0]["tool_name"] == "pay_invoice"
    assert exc_info.value.execution_id == "exec-park-1"
    saved = ledger.get("exec-park-1")
    assert saved is not None
    assert saved.state == ParkedState.PENDING.value
    assert saved.block_kind == BlockKind.APPROVAL.value


@pytest.mark.asyncio
async def test_non_blocking_parking_allows_concurrent_same_session_query() -> None:
    priv, kid, pub_keys = _make_keypair()
    client = _NonBlockingClient(pub_keys, priv, kid)
    store = _MemoryExecutionStore()

    @tool
    def get_invoice(invoice_id: str) -> str:
        """Read-only invoice getter."""
        return f"Invoice {invoice_id}: amount=5000"

    @tool
    def transfer_money(recipient: str, amount: float) -> str:
        """Transfer funds."""
        return f"Sent {amount} to {recipient}"

    # Query A attempts transfer -> triggers policy violation / park
    # Query B asks a harmless read question -> answers immediately on same session_id
    llm = _ScriptedLLM([
        AIMessage(
            content="",
            tool_calls=[{
                "name": "transfer_money",
                "args": {"recipient": "vendor", "amount": 250000},
                "id": "tc_a1",
            }],
        ),
        AIMessage(content="Your status check is complete. Current account balance is 5000."),
    ])

    agent = (
        Aegis(name="park-agent", mode="enforce")
        .with_provider(llm)  # type: ignore[arg-type]
        .with_tools([get_invoice, transfer_money])
        .with_policy(NaturalLanguagePolicy("Never transfer money above 100000"))
        .with_hitl("dashboard", client=client)
        .with_approval_public_keys(pub_keys)
    )
    agent._execution_store = store
    await agent.initialize()
    await agent.start()

    try:
        res_a = await agent.submit(
            "Transfer 250000 to Alice for invoice INV-9988",
            correlation_id="shared-session-1",
        )
        assert res_a.status == ExecutionStatus.PARKED.value
        assert res_a.outcome == ExecutionOutcome.POLICY_VIOLATION.value
        assert res_a.report.summary.display_model == "Aegis"
        assert res_a.report.planner.model == "Aegis"
        assert len(res_a.approvals) == 1
        assert len(agent.parked_requests) == 1
        summary = agent.parked_requests[0]
        assert "Alice" not in str(summary.get("actions"))

        # Same session_id must NOT wait or fail INVALID_CHAT_HISTORY!
        res_b = await agent.run(
            "What is my account status",
            correlation_id="shared-session-1",
        )
        assert res_b.status == ExecutionStatus.SUCCESS.value
        assert res_b.outcome == ExecutionOutcome.SUCCESS.value
        assert "status check is complete" in res_b.output

        # Cancel parked A cleanly
        cancelled = await agent.cancel_parked(res_a.execution_id, reason="User cancelled")
        assert cancelled is True
        assert agent.parked_requests == []
        updated_rep = store.load(res_a.execution_id)
        assert updated_rep is not None
        assert updated_rep.status == ExecutionStatus.CANCELLED
        assert updated_rep.outcome == ExecutionOutcome.CANCELLED.value
    finally:
        await agent.shutdown()


def test_ledger_monotonic_claim_and_encrypted_file_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = InMemoryParkedLedger()
    batch = ParkedBatch(
        batch_id="batch_1",
        execution_id="exec_1",
        session_id="sess_1",
        graph_thread_id="sess_1:exec_1",
        prompt="Confidential secret_token_xyz",
        block_kind=BlockKind.POLICY.value,
        actions=[
            ParkedAction(
                tool_call_id="tc_1",
                tool_name="pay_invoice",
                args={"api_key": "super_secret_arg_123", "amount": 5000},
                args_hash="abc",
                client_nonce="nonce1",
                approval_id="apr_1",
            )
        ],
    )
    ledger.save(batch)
    assert ledger.claim_for_resume("exec_1") is True
    assert ledger.claim_for_resume("exec_1") is False  # Already RESUMING

    ledger.update_state("exec_1", ParkedState.RESUMED.value)
    ledger.update_state("exec_1", ParkedState.PENDING.value)  # Cannot regress terminal
    assert ledger.get("exec_1").state == ParkedState.RESUMED.value  # type: ignore[union-attr]

    # FileParkedLedger must fail closed if AEGIS_PARK_LEDGER_KEY is absent
    monkeypatch.delenv("AEGIS_PARK_LEDGER_KEY", raising=False)
    enc_path = tmp_path / "parked.enc"
    with pytest.raises(ValueError, match="AEGIS_PARK_LEDGER_KEY"):
        FileParkedLedger(enc_path)

    f_ledger = FileParkedLedger(enc_path, encryption_key="unit-test-32-byte-secret-passphrase")
    f_ledger.save(batch)
    raw_disk = enc_path.read_bytes()
    assert b"super_secret_arg_123" not in raw_disk
    assert b"secret_token_xyz" not in raw_disk

    reloaded = FileParkedLedger(enc_path, encryption_key="unit-test-32-byte-secret-passphrase")
    loaded_batch = reloaded.get("exec_1")
    assert loaded_batch is not None
    assert loaded_batch.actions[0].args["api_key"] == "super_secret_arg_123"


@pytest.mark.asyncio
async def test_resume_worker_tick_expiry_denial_and_approved_commit() -> None:
    priv, kid, pub_keys = _make_keypair()
    client = _NonBlockingClient(pub_keys, priv, kid)
    ledger = InMemoryParkedLedger()
    transcript = SessionTranscript()
    handler_calls: list[str] = []

    async def _handler(batch: ParkedBatch, grants: dict[str, Any]) -> dict[str, Any]:
        handler_calls.append(batch.execution_id)
        assert "tc_ok" in grants
        return {"state": ParkedState.RESUMED.value, "output": "Approved payment finished"}

    worker = ResumeWorker(
        ledger=ledger,
        approval_client=client,
        approval_public_keys=pub_keys,
        session_transcript=transcript,
        resume_handler=_handler,
    )

    # 1. Approved batch -> verified grant -> handler called -> transcript committed
    args_ok = {"amount": 50000}
    act_ok = ParkedAction(
        tool_call_id="tc_ok",
        tool_name="pay_invoice",
        args=args_ok,
        args_hash=compute_args_hash("pay_invoice", args_ok),
        client_nonce="n_ok",
        approval_id="apr_ok",
    )
    batch_ok = ParkedBatch(
        batch_id="b_ok",
        execution_id="exec_ok",
        session_id="sess_w",
        graph_thread_id="sess_w:exec_ok",
        prompt="Pay invoice now",
        expires_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        actions=[act_ok],
    )
    ledger.save(batch_ok)
    client.records["apr_ok"] = _sign_record(
        priv,
        kid,
        approval_id="apr_ok",
        execution_id="exec_ok",
        session_id="sess_w",
        tool_call_id="tc_ok",
        tool_name="pay_invoice",
        args=args_ok,
        client_nonce="n_ok",
    )

    # 2. Expired batch -> auto-transitions to EXPIRED
    batch_exp = ParkedBatch(
        batch_id="b_exp",
        execution_id="exec_exp",
        session_id="sess_w",
        graph_thread_id="sess_w:exec_exp",
        prompt="Stale prompt",
        expires_at=(datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat(),
        actions=[
            ParkedAction(
                tool_call_id="tc_exp",
                tool_name="pay_invoice",
                args={},
                args_hash="h",
                client_nonce="n",
                approval_id="apr_exp",
            )
        ],
    )
    ledger.save(batch_exp)

    processed = await worker.tick()
    assert processed == 2
    assert handler_calls == ["exec_ok"]
    assert ledger.get("exec_ok").state == ParkedState.RESUMED.value  # type: ignore[union-attr]
    # Expired batch should be flushed (deleted) from ledger after expiry
    assert ledger.get("exec_exp") is None
    committed = transcript.get_messages("sess_w")
    assert len(committed) == 2
    assert committed[0].content == "Pay invoice now"
    assert committed[1].content == "Approved payment finished"
