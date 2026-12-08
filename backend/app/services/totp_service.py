"""Pure-Python RFC 6238 TOTP MFA & AES-GCM encrypted secret / recovery code helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
from typing import Optional
import urllib.parse

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import settings

_AAD = b"aegis-mfa-secret-v1"


def _encryption_key() -> bytes:
    raw = (
        os.environ.get("AEGIS_DATA_ENCRYPTION_KEY")
        or getattr(settings, "AEGIS_DATA_ENCRYPTION_KEY", None)
        or settings.JWT_SECRET
    )
    return hashlib.sha256(f"aegis-mfa:{raw}".encode("utf-8")).digest()


def encrypt_secret(plaintext: str) -> str:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(_encryption_key()).encrypt(nonce, plaintext.encode("utf-8"), _AAD)
    return base64.b64encode(nonce + ct).decode("ascii")


def decrypt_secret(blob: str) -> str:
    raw = base64.b64decode(blob.encode("ascii"))
    nonce, ct = raw[:12], raw[12:]
    return AESGCM(_encryption_key()).decrypt(nonce, ct, _AAD).decode("utf-8")


def generate_totp_secret() -> str:
    """Generate a 160-bit Base32 TOTP secret (compatible with Google Authenticator / Authy)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def build_otpauth_uri(*, secret: str, email: str, issuer: str = "Aegis Cloud") -> str:
    label = urllib.parse.quote(f"{issuer}:{email}")
    iss_q = urllib.parse.quote(issuer)
    return f"otpauth://totp/{label}?secret={secret}&issuer={iss_q}&algorithm=SHA1&digits=6&period=30"


def compute_totp(secret: str, for_time: Optional[float] = None, period: int = 30, digits: int = 6) -> tuple[str, int]:
    padded = secret.strip().upper()
    padded += "=" * (-len(padded) % 8)
    key = base64.b32decode(padded, casefold=True)
    counter = int((for_time if for_time is not None else time.time()) // period)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return str(code_int).zfill(digits), counter


def verify_totp_code(
    secret: str,
    code: str,
    *,
    window: int = 1,
    last_used_counter: Optional[int] = None,
    now: Optional[float] = None,
) -> Optional[int]:
    """Verify 6-digit TOTP code with replay prevention. Returns matched counter or None."""
    cleaned = str(code or "").strip().replace(" ", "")
    if len(cleaned) != 6 or not cleaned.isdigit():
        return None
    ts = now if now is not None else time.time()
    for delta in range(-window, window + 1):
        candidate, counter = compute_totp(secret, for_time=ts + (delta * 30))
        if hmac.compare_digest(candidate, cleaned):
            if last_used_counter is not None and counter <= last_used_counter:
                return None
            return counter
    return None


def generate_recovery_codes(count: int = 8) -> tuple[list[str], list[str]]:
    """Return ``(plaintext_codes, sha256_hashes)`` for single-use MFA recovery."""
    plain: list[str] = []
    hashes: list[str] = []
    for _ in range(count):
        raw = f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        plain.append(raw)
        hashes.append(hash_recovery_code(raw))
    return plain, hashes


def hash_recovery_code(code: str) -> str:
    norm = str(code or "").strip().upper()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()
