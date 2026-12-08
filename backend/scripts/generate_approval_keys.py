"""Generate an Ed25519 keypair for Aegis 2.1.0 dashboard approval receipt signing."""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def generate_ed25519_keypair(key_id: str | None = None) -> dict[str, str]:
    """Return a newly generated Ed25519 keypair encoded cleanly for env/config use."""
    effective_key_id = key_id or (
        f"aegis-approval-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{secrets.token_hex(4)}"
    )
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()

    priv_raw = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_raw = public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    priv_b64u = base64.urlsafe_b64encode(priv_raw).decode("ascii").rstrip("=")
    pub_b64u = base64.urlsafe_b64encode(pub_raw).decode("ascii").rstrip("=")

    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    pub_pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")

    return {
        "key_id": effective_key_id,
        "private_key": priv_b64u,
        "public_key": pub_b64u,
        "private_key_pem": priv_pem,
        "public_key_pem": pub_pem,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Ed25519 approval signing keys")
    parser.add_argument("--key-id", default=None, help="Explicit key identifier")
    parser.add_argument("--public-keys-file", type=Path, default=None, help="Optional path to write SDK public keys JSON")
    args = parser.parse_args()

    bundle = generate_ed25519_keypair(args.key_id)
    public_map = {bundle["key_id"]: bundle["public_key"]}

    if args.public_keys_file is not None:
        args.public_keys_file.parent.mkdir(parents=True, exist_ok=True)
        args.public_keys_file.write_text(json.dumps(public_map, indent=2) + "\n", encoding="utf-8")

    print("# Backend environment variables (store private key in secret manager; never commit):")
    print(f"APPROVAL_RECEIPT_KEY_ID={bundle['key_id']}")
    print(f"APPROVAL_RECEIPT_PRIVATE_KEY={bundle['private_key']}")
    print()
    print("# SDK environment variable / .with_approval_public_keys(...):")
    print(f"AEGIS_APPROVAL_PUBLIC_KEYS={json.dumps(public_map)}")


if __name__ == "__main__":
    main()
