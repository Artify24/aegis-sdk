"""Enterprise SSO service (OIDC PKCE + JWKS verification + SAML config schema)."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import logging
import secrets
from typing import Any, Optional
import urllib.parse

from fastapi import HTTPException
import httpx
import jwt

from app.config import settings
from app.services.redis_service import _getdel, _setex
from app.services.totp_service import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)

_SSO_STATE_TTL = 300  # 5 minutes


def extract_email_domain(email: str) -> str:
    parts = str(email or "").strip().lower().rsplit("@", 1)
    return parts[1] if len(parts) == 2 else ""


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


async def fetch_oidc_discovery(issuer: str) -> dict[str, Any]:
    base = issuer.rstrip("/")
    url = f"{base}/.well-known/openid-configuration"
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("authorization_endpoint"):
            raise ValueError("Invalid OIDC discovery metadata")
        return data


async def create_oidc_login_redirect(db: Any, *, domain: str, redirect_uri: str) -> str:
    norm_domain = str(domain or "").strip().lower()
    cfg = await db.sso_configs.find_one({"domain": norm_domain, "is_active": True})
    if not cfg:
        raise HTTPException(status_code=404, detail="No active SSO provider configured for this domain")
    if str(cfg.get("protocol", "oidc")).lower() != "oidc":
        raise HTTPException(
            status_code=501,
            detail="SAML 2.0 assertion consumer requires SAML IdP runtime adapter; configure OIDC for this domain.",
        )

    discovery = await fetch_oidc_discovery(cfg["issuer"])
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    code_verifier = secrets.token_urlsafe(48)

    await _setex(
        f"aegis:sso:state:{state}",
        _SSO_STATE_TTL,
        json.dumps({
            "domain": norm_domain,
            "workspace_id": cfg["workspace_id"],
            "nonce": nonce,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
        }),
    )

    params = {
        "response_type": "code",
        "client_id": cfg["client_id"],
        "redirect_uri": redirect_uri,
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": _pkce_challenge(code_verifier),
        "code_challenge_method": "S256",
    }
    auth_endpoint = discovery["authorization_endpoint"]
    sep = "&" if "?" in auth_endpoint else "?"
    return f"{auth_endpoint}{sep}{urllib.parse.urlencode(params)}"


async def verify_oidc_callback(
    db: Any,
    *,
    code: str,
    state: str,
) -> dict[str, Any]:
    raw_state = await _getdel(f"aegis:sso:state:{state}")
    if not raw_state:
        raise HTTPException(status_code=400, detail="Invalid or expired SSO state")
    st = json.loads(raw_state)

    cfg = await db.sso_configs.find_one({"domain": st["domain"], "is_active": True})
    if not cfg:
        raise HTTPException(status_code=404, detail="SSO provider configuration missing")

    discovery = await fetch_oidc_discovery(cfg["issuer"])
    token_endpoint = discovery.get("token_endpoint")
    jwks_uri = discovery.get("jwks_uri")
    if not token_endpoint or not jwks_uri:
        raise HTTPException(status_code=502, detail="OIDC provider discovery incomplete")

    client_secret = decrypt_secret(cfg["client_secret_encrypted"])
    async with httpx.AsyncClient(timeout=10.0) as client:
        tok_resp = await client.post(
            token_endpoint,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": st["redirect_uri"],
                "client_id": cfg["client_id"],
                "client_secret": client_secret,
                "code_verifier": st["code_verifier"],
            },
        )
        if tok_resp.status_code != 200:
            raise HTTPException(status_code=401, detail="OIDC token exchange failed")
        tok_data = tok_resp.json()

        id_token = tok_data.get("id_token")
        if not id_token:
            raise HTTPException(status_code=401, detail="Missing id_token from OIDC provider")

        jwks_resp = await client.get(jwks_uri)
        jwks_resp.raise_for_status()
        jwks = jwks_resp.json()

    header = jwt.get_unverified_header(id_token)
    kid = header.get("kid")
    signing_key = None
    for jwk_dict in jwks.get("keys", []):
        if kid is None or jwk_dict.get("kid") == kid:
            signing_key = jwt.PyJWK.from_dict(jwk_dict).key
            break
    if signing_key is None:
        raise HTTPException(status_code=401, detail="Unable to match OIDC signing key")

    try:
        claims = jwt.decode(
            id_token,
            signing_key,
            algorithms=["RS256", "ES256", "PS256"],
            audience=cfg["client_id"],
            issuer=discovery.get("issuer") or cfg["issuer"],
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail=f"Invalid OIDC id_token: {exc}")

    if claims.get("nonce") != st["nonce"]:
        raise HTTPException(status_code=401, detail="OIDC nonce mismatch")
    if not claims.get("email_verified", False):
        raise HTTPException(status_code=403, detail="OIDC email is not verified by identity provider")

    email = str(claims.get("email") or "").strip().lower()
    if not email or extract_email_domain(email) != st["domain"]:
        raise HTTPException(status_code=403, detail="OIDC email domain does not match configured SSO domain")

    return {
        "email": email,
        "name": str(claims.get("name") or email.split("@", 1)[0]),
        "workspace_id": cfg["workspace_id"],
        "jit_default_role": str(cfg.get("jit_default_role") or "member"),
        "domain": st["domain"],
    }


def serialize_sso_config(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "workspace_id": doc["workspace_id"],
        "domain": doc["domain"],
        "protocol": doc.get("protocol", "oidc"),
        "issuer": doc.get("issuer"),
        "client_id": doc.get("client_id"),
        "jit_default_role": doc.get("jit_default_role", "member"),
        "enforced": bool(doc.get("enforced", False)),
        "is_active": bool(doc.get("is_active", True)),
        "created_at": doc.get("created_at"),
    }


def encrypt_sso_client_secret(raw_secret: str) -> str:
    return encrypt_secret(raw_secret)
