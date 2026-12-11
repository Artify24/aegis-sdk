"""Backend A5 + P0 metadata-only report ingestion tests."""

from __future__ import annotations

from fastapi import HTTPException
import pytest

from app.models import SDKApprovalCreate
from app.services.execution_service import get_report_summary, validate_report


def test_validate_report_rejects_forbidden_fields_in_metadata_only_mode() -> None:
    bad_report = {
        "data_mode": "metadata_only",
        "status": "SUCCESS",
        "prompt": "raw user prompt",
        "context": {"execution_id": "exec-1", "agent_id": "agent-a"},
    }
    with pytest.raises(HTTPException) as exc:
        validate_report(bad_report, "proj-1")
    assert exc.value.status_code == 422
    assert "prompt" in str(exc.value.detail)


def test_validate_report_accepts_metadata_only_and_populates_summary() -> None:
    good_report = {
        "data_mode": "metadata_only",
        "status": "BLOCKED",
        "outcome": "POLICY_VIOLATION",
        "prompt_hash": "abc123",
        "context": {"execution_id": "exec-2", "agent_id": "finance-1"},
        "governance": {"rule_id": "policy:deny:raw_sql", "policy_result": "VIOLATION"},
        "tool_calls": [{"tool_name": "raw_sql", "args_hash": "hash999", "rule_id": "policy:deny:raw_sql", "decision": "BLOCK"}],
    }
    validate_report(good_report, "proj-1")
    assert good_report["context"]["project_id"] == "proj-1"
    assert good_report["audit"]["created_at"]

    summary = get_report_summary(good_report)
    assert summary["execution_id"] == "exec-2"
    assert summary["agent_id"] == "finance-1"
    assert summary["data_mode"] == "metadata_only"
    assert summary["args_hash"] == "hash999"
    assert summary["rule_id"] == "policy:deny:raw_sql"
    assert summary["tool_name"] == "raw_sql"
    assert summary["tools_used"] == ["raw_sql"]
    assert summary["outcome"] == "POLICY_VIOLATION"


def test_sdk_approval_create_supports_1hr_ttl() -> None:
    req = SDKApprovalCreate(
        execution_id="exec-1",
        session_id="sess-1",
        tool_call_id="tc-1",
        tool_name="AEGIS_PROMPT_GATE",
        args_hash="a" * 64,
        client_nonce="nonce_123456",
        idempotency_key="idem-1",
        approval_kind="SECURITY_OVERRIDE",
        action_scope="PROMPT",
    )
    assert req.ttl_seconds == 3600
