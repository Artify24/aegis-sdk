"""Phase 4 backend tests: fail-fast prod config validation and multi-key rotation."""

from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from app.config import Settings, validate_production_config
from app.services.approval_service import get_approval_public_keys_payload


def test_4a_backend_prod_config_fail_fast(monkeypatch):
    monkeypatch.delenv("ALLOW_INSECURE_LOCAL_TLS", raising=False)
    unsafe = Settings(
        ENVIRONMENT="production",
        JWT_SECRET="short",
        CORS_ORIGINS=["*"],
        MONGODB_URL="mongodb://user:pass@prod-db.example.com:27017/aegis",
        REDIS_URL="redis://prod-redis.example.com:6379",
        COOKIE_SECURE=False,
    )
    with pytest.raises(RuntimeError) as exc:
        validate_production_config(unsafe)
    msg = str(exc.value)
    assert "JWT_SECRET" in msg
    assert "CORS_ORIGINS" in msg
    assert "MONGODB_URL" in msg
    assert "REDIS_URL" in msg
    assert "COOKIE_SECURE" in msg

    safe = Settings(
        ENVIRONMENT="production",
        JWT_SECRET="A" * 48,
        CORS_ORIGINS=["https://app.aegis.example.com"],
        MONGODB_URL="mongodb+srv://aegis_app:pass@cluster.example.com/aegis",
        REDIS_URL="rediss://default:pass@redis.example.com:6379",
        COOKIE_SECURE=True,
    )
    validate_production_config(safe)


def test_4b_backend_approval_public_keys_rotation_overlap(monkeypatch):
    old_priv = Ed25519PrivateKey.generate()
    old_pub = base64.urlsafe_b64encode(
        old_priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    ).decode("ascii").rstrip("=")

    monkeypatch.setenv("APPROVAL_PUBLIC_KEYS", json.dumps({"k_old": old_pub}))
    payload = get_approval_public_keys_payload()
    assert "k_old" in payload["keys"]
    assert payload["active_key_id"] in payload["keys"]
