"""Phase 3 tests: email verification, password reset + revocation, TOTP MFA, and OIDC SSO."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import re
from typing import Any
import urllib.parse

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
import pytest

from app.database import setup_indexes
from app.main import app
from app.services.email_service import get_console_outbox
from app.services.totp_service import compute_totp


def _async_client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _extract_token_from_outbox(email: str, path_prefix: str) -> str:
    for item in reversed(get_console_outbox()):
        if item.to == email and path_prefix in item.text_body:
            m = re.search(rf"{re.escape(path_prefix)}\?token=([A-Za-z0-9_\-]+)", item.text_body)
            if m:
                return m.group(1)
    raise AssertionError(f"Token for {email} ({path_prefix}) not found in outbox")


def test_email_verification_and_password_reset_revokes_sessions(fake_db, monkeypatch):
    get_console_outbox().clear()
    monkeypatch.setenv("REQUIRE_VERIFIED_EMAIL", "true")

    async def flow():
        await setup_indexes()
        async with _async_client() as client:
            r_reg = await client.post(
                "/api/auth/register",
                json={"username": "verifyme", "email": "verify@example.com", "password": "OldPassword123!"},
            )
            assert r_reg.status_code == 200
            assert r_reg.json()["is_verified"] is False

            # Unverified user blocked when REQUIRE_VERIFIED_EMAIL=true
            r_blk = await client.post(
                "/api/auth/login",
                json={"email": "verify@example.com", "password": "OldPassword123!"},
            )
            assert r_blk.status_code == 403

            ver_tok = _extract_token_from_outbox("verify@example.com", "/verify-email")
            # Raw token is NOT stored in DB
            stored_doc = await fake_db.email_tokens.find_one({"email": "verify@example.com"})
            assert stored_doc is not None and stored_doc["token_hash"] != ver_tok

            r_ver = await client.post("/api/auth/verify-email", json={"token": ver_tok})
            assert r_ver.status_code == 200
            assert r_ver.json()["verified"] is True

            # Replay fails
            r_ver_replay = await client.post("/api/auth/verify-email", json={"token": ver_tok})
            assert r_ver_replay.status_code == 400

            # Login succeeds after verification
            r_login = await client.post(
                "/api/auth/login",
                json={"email": "verify@example.com", "password": "OldPassword123!"},
            )
            assert r_login.status_code == 200
            old_access = r_login.json()["access_token"]
            old_refresh = r_login.json()["refresh_token"]

            # Forgot password returns identical 202 for unknown and known email
            r_unk = await client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
            r_kno = await client.post("/api/auth/forgot-password", json={"email": "verify@example.com"})
            assert r_unk.status_code == 202 and r_kno.status_code == 202
            assert r_unk.json() == r_kno.json()

            reset_tok = _extract_token_from_outbox("verify@example.com", "/reset-password")
            r_rst = await client.post(
                "/api/auth/reset-password",
                json={"token": reset_tok, "new_password": "NewStrongPassword456!"},
            )
            assert r_rst.status_code == 200

            # Replay fails
            assert (
                await client.post(
                    "/api/auth/reset-password",
                    json={"token": reset_tok, "new_password": "AnotherPassword789!"},
                )
            ).status_code == 400

            # Previously issued access & refresh tokens are immediately invalidated
            assert (
                await client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_access}"})
            ).status_code == 401
            assert (
                await client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {old_refresh}"})
            ).status_code == 401

            # New password works
            r_new = await client.post(
                "/api/auth/login",
                json={"email": "verify@example.com", "password": "NewStrongPassword456!"},
            )
            assert r_new.status_code == 200

    asyncio.run(flow())


def test_totp_mfa_enrollment_challenge_replay_guard_and_recovery(fake_db):
    async def flow():
        await setup_indexes()
        async with _async_client() as client:
            await client.post(
                "/api/auth/register",
                json={"username": "mfauser", "email": "mfa@example.com", "password": "Password123!"},
            )
            r_login = await client.post(
                "/api/auth/login",
                json={"email": "mfa@example.com", "password": "Password123!"},
            )
            access_jwt = r_login.json()["access_token"]

            r_enr = await client.post(
                "/api/auth/mfa/enroll",
                headers={"Authorization": f"Bearer {access_jwt}"},
            )
            assert r_enr.status_code == 200
            secret = r_enr.json()["secret"]
            recovery_codes = r_enr.json()["recovery_codes"]
            assert len(recovery_codes) == 8

            code_now, _ = compute_totp(secret)
            r_ver = await client.post(
                "/api/auth/mfa/verify",
                json={"code": code_now},
                headers={"Authorization": f"Bearer {access_jwt}"},
            )
            assert r_ver.status_code == 200
            assert r_ver.json()["mfa_enabled"] is True

            # Login now requires MFA challenge and does NOT issue auth cookies yet
            r_step1 = await client.post(
                "/api/auth/login",
                json={"email": "mfa@example.com", "password": "Password123!"},
                headers={"X-Auth-Transport": "cookie"},
            )
            assert r_step1.status_code == 200
            assert r_step1.json()["mfa_required"] is True
            challenge_tok = r_step1.json()["challenge_token"]

            # Replaying the exact same TOTP code from the same 30s counter is rejected
            r_replay = await client.post(
                "/api/auth/mfa/challenge",
                json={"challenge_token": challenge_tok, "code": code_now},
            )
            assert r_replay.status_code == 401

            # Single-use recovery code succeeds and grants cookies
            r_rec = await client.post(
                "/api/auth/mfa/challenge",
                json={"challenge_token": challenge_tok, "code": recovery_codes[0]},
                headers={"X-Auth-Transport": "cookie"},
            )
            assert r_rec.status_code == 200
            assert r_rec.json()["user"]["mfa_enabled"] is True
            assert "aegis_access_token" in r_rec.cookies

            # Reusing same recovery code fails
            assert (
                await client.post(
                    "/api/auth/mfa/challenge",
                    json={"challenge_token": challenge_tok, "code": recovery_codes[0]},
                )
            ).status_code == 401

            # Disable MFA using second recovery code
            r_dis = await client.post(
                "/api/auth/mfa/disable",
                json={"password": "Password123!", "code": recovery_codes[1]},
                headers={"Authorization": f"Bearer {access_jwt}"},
            )
            assert r_dis.status_code == 200
            assert r_dis.json()["mfa_enabled"] is False

    asyncio.run(flow())


def test_oidc_sso_pkce_jwks_jit_provisioning_and_enforced_domain(fake_db, monkeypatch):
    priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv_key.public_key()))
    jwk_dict["kid"] = "oidc-k1"
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"

    captured_nonce: dict[str, str] = {}

    class _FakeResp:
        def __init__(self, status_code: int, data: dict[str, Any]):
            self.status_code = status_code
            self._data = data

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> dict[str, Any]:
            return self._data

    class _FakeAsyncHttpx:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str, **kwargs):
            if url.endswith("/.well-known/openid-configuration"):
                return _FakeResp(200, {
                    "issuer": "https://idp.acme.test",
                    "authorization_endpoint": "https://idp.acme.test/authorize",
                    "token_endpoint": "https://idp.acme.test/token",
                    "jwks_uri": "https://idp.acme.test/jwks.json",
                })
            if url == "https://idp.acme.test/jwks.json":
                return _FakeResp(200, {"keys": [jwk_dict]})
            raise AssertionError(f"Unexpected GET {url}")

        async def post(self, url: str, data: dict[str, Any] | None = None, **kwargs):
            assert url == "https://idp.acme.test/token"
            assert data and data.get("code") == "auth-code-123"
            assert data.get("code_verifier")
            now_ts = int(datetime.now(timezone.utc).timestamp())
            id_token = jwt.encode(
                {
                    "iss": "https://idp.acme.test",
                    "aud": "acme-client-id",
                    "sub": "idp-user-42",
                    "email": "sso.alice@acme.example",
                    "email_verified": True,
                    "name": "Alice Acme",
                    "nonce": captured_nonce["nonce"],
                    "iat": now_ts,
                    "exp": now_ts + 300,
                },
                priv_key,
                algorithm="RS256",
                headers={"kid": "oidc-k1"},
            )
            return _FakeResp(200, {"id_token": id_token, "access_token": "idp-at"})

    from app.services import sso_service
    _RealAsyncClient = httpx.AsyncClient

    class _RoutedAsyncClient:
        def __init__(self, *args, **kwargs):
            self._inner = (
                _FakeAsyncHttpx(*args, **kwargs)
                if kwargs.get("transport") is None
                else _RealAsyncClient(*args, **kwargs)
            )

        async def __aenter__(self):
            return await self._inner.__aenter__()

        async def __aexit__(self, *args):
            return await self._inner.__aexit__(*args)

    monkeypatch.setattr(sso_service.httpx, "AsyncClient", _RoutedAsyncClient)

    async def flow():
        await setup_indexes()
        async with _async_client() as client:
            # Workspace owner creates an enforced OIDC config for acme.test
            r_owner_reg = await client.post(
                "/api/auth/register",
                json={"username": "acmeowner", "email": "owner@other.example", "password": "Password123!"},
            )
            assert r_owner_reg.status_code == 200, r_owner_reg.text
            owner_login = await client.post(
                "/api/auth/login",
                json={"email": "owner@other.example", "password": "Password123!"},
            )
            assert owner_login.status_code == 200, owner_login.text
            owner_jwt = owner_login.json()["access_token"]
            ws_res = await client.get("/api/workspaces", headers={"Authorization": f"Bearer {owner_jwt}"})
            ws_id = ws_res.json()[0]["workspace_id"]

            cfg_res = await client.post(
                "/api/auth/sso/configs",
                json={
                    "workspace_id": ws_id,
                    "domain": "acme.example",
                    "protocol": "oidc",
                    "issuer": "https://idp.acme.test",
                    "client_id": "acme-client-id",
                    "client_secret": "acme-super-secret",
                    "jit_default_role": "approver",
                    "enforced": True,
                },
                headers={"Authorization": f"Bearer {owner_jwt}"},
            )
            assert cfg_res.status_code == 201
            assert "client_secret" not in cfg_res.json()

            # Enforced SSO blocks password login for @acme.example
            blk_pw = await client.post(
                "/api/auth/login",
                json={"email": "sso.alice@acme.example", "password": "Password123!"},
            )
            assert blk_pw.status_code == 403

            # Start OIDC PKCE login
            start_res = await client.get("/api/auth/sso/oidc/login?domain=acme.example")
            assert start_res.status_code == 200
            auth_url = start_res.json()["authorization_url"]
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)
            assert qs["code_challenge_method"] == ["S256"]
            state_val = qs["state"][0]
            captured_nonce["nonce"] = qs["nonce"][0]

            # Complete OIDC callback -> JIT provisions user + workspace_members + sets cookies
            cb_res = await client.get(
                f"/api/auth/sso/oidc/callback?code=auth-code-123&state={urllib.parse.quote(state_val)}",
                headers={"X-Auth-Transport": "cookie"},
            )
            assert cb_res.status_code == 200
            assert cb_res.json()["user"]["email"] == "sso.alice@acme.example"
            assert cb_res.json()["user"]["is_verified"] is True
            assert "aegis_access_token" in cb_res.cookies

            # JIT user has 'approver' role in Acme's workspace
            ws_alice = await client.get("/api/workspaces")
            assert ws_alice.status_code == 200
            assert any(w["workspace_id"] == ws_id and w["role"] == "approver" for w in ws_alice.json())

    asyncio.run(flow())
