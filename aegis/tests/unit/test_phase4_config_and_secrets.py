"""Phase 4 SDK tests: fail-fast prod config, secret scrubbing, and Ed25519 key rotation overlap."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging

import pytest

from aegis.packages.config import AegisConfig, validate_sdk_config
from aegis.packages.hitl.binding import ApprovalGrant, compute_args_hash
from aegis.packages.observability.store import SecretRedactingFilter, scrub_sensitive_telemetry
from aegis.tests.unit.test_phase3_hardening import _make_ed25519_pair, _sign_receipt


def test_4a_sdk_prod_config_fail_fast(monkeypatch):
    monkeypatch.delenv("AEGIS_PARK_LEDGER_KEY", raising=False)
    monkeypatch.delenv("AEGIS_HITL_SECRET", raising=False)

    # Dev allows memory
    validate_sdk_config(AegisConfig(model="gpt-4o-mini", environment="development", state_backend="memory"))

    # Prod rejects memory
    with pytest.raises(ValueError, match="state_backend cannot be 'memory'"):
        validate_sdk_config(AegisConfig(model="gpt-4o-mini", environment="production", state_backend="memory"))

    # Prod rejects missing encryption key & HITL secret
    with pytest.raises(ValueError, match="AEGIS_PARK_LEDGER_KEY"):
        validate_sdk_config(
            AegisConfig(
                model="gpt-4o-mini",
                environment="production",
                state_backend="mongo",
                state_url="mongodb+srv://u:p@cluster.example.com/aegis",
            )
        )

    monkeypatch.setenv("AEGIS_HITL_SECRET", "prod-hitl-secret-32-bytes-minimum!!")
    validate_sdk_config(
        AegisConfig(
            model="gpt-4o-mini",
            environment="production",
            state_backend="mongo",
            state_url="mongodb+srv://u:p@cluster.example.com/aegis",
            state_encryption_key="prod-enc-key",
        )
    )


def test_4b_secret_scrubbing_telemetry_and_logs():
    sample = {
        "api_key": "sk-secret1234567890",
        "nested": {
            "auth_header": "Bearer super_secret_jwt_token_value",
            "db_err": "Failed connecting to mongodb+srv://admin:s3cr3tp4ss@db.example.com/aegis",
            "redis_err": "Timeout on rediss://default:r3d1spass@cache.example.com:6379",
        },
    }
    scrubbed = scrub_sensitive_telemetry(sample)
    serialized = str(scrubbed)
    assert "sk-secret1234567890" not in serialized
    assert "super_secret_jwt_token_value" not in serialized
    assert "s3cr3tp4ss" not in serialized
    assert "r3d1spass" not in serialized

    flt = SecretRedactingFilter()
    rec = logging.LogRecord(
        name="aegis.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Connected with Bearer my_secret_token_123 and mongodb://user:topsecret@host/db",
        args=(),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    assert "my_secret_token_123" not in rec.msg
    assert "topsecret" not in rec.msg


def test_4b_ed25519_key_rotation_overlap_drill():
    priv_old, pub_old = _make_ed25519_pair()
    priv_new, pub_new = _make_ed25519_pair()
    overlap_keys = {"k1": pub_old, "k2": pub_new}

    now = datetime.now(timezone.utc)
    args = {"to": "ops@example.com"}
    claims = {
        "approval_id": "apr-rot",
        "execution_id": "exec-rot",
        "session_id": "sess-rot",
        "tool_call_id": "tc-rot",
        "tool_name": "send_email",
        "args_hash": compute_args_hash("send_email", args),
        "client_nonce": "nonce-rot",
        "approval_kind": "TOOL_APPROVAL",
        "action_scope": "TOOL",
        "project_id": "proj-1",
        "workspace_id": "ws-1",
        "decided_by": "user-1",
        "decided_at": now.isoformat(),
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=5)).isoformat(),
    }

    r_old = _sign_receipt(priv_old, "k1", claims)
    r_new = _sign_receipt(priv_new, "k2", claims)

    g_old = ApprovalGrant.from_backend_record({"receipt": r_old}, public_keys=overlap_keys)
    g_new = ApprovalGrant.from_backend_record({"receipt": r_new}, public_keys=overlap_keys)
    assert g_old.key_id == "k1"
    assert g_new.key_id == "k2"
