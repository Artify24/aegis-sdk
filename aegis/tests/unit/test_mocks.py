"""Shared test mocks for Aegis SDK unit tests."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from aegis.packages.hitl.client import ApprovalClient
from aegis.packages.hitl.binding import load_approval_public_keys


# Generate a test keypair for mock client
_test_priv, _test_pub = None, None


def _get_test_keypair() -> tuple[str, str]:
    """Get or generate a test Ed25519 keypair."""
    global _test_priv, _test_pub
    if _test_pub is None:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        import base64
        priv = Ed25519PrivateKey.generate()
        pub_raw = priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        _test_pub = base64.urlsafe_b64encode(pub_raw).decode("ascii").rstrip("=")
    return _test_pub


try:
    from cryptography.hazmat.primitives import serialization
except ImportError:
    pass


class MockApprovalClient:
    """Minimal mock ApprovalClient for tests that don't need full HTTP mocking."""
    
    def __init__(
        self,
        *,
        approval_public_keys: Optional[dict[str, str]] = None,
        bootstrap_data: Optional[dict[str, Any]] = None,
        generate_test_keys: bool = False,
    ):
        # Only generate test keys if explicitly requested
        if generate_test_keys and approval_public_keys is None:
            test_pub = _get_test_keypair()
            approval_public_keys = {"test-key-1": test_pub}
        
        self._approval_public_keys = (
            load_approval_public_keys(approval_public_keys) if approval_public_keys else None
        )
        self._bootstrap_data = bootstrap_data or {
            "policies": [],
            "approval_public_keys": dict(approval_public_keys) if approval_public_keys else {},
            "security_override_enabled": True,
            "park_ledger_key": "test-ledger-key",
        }
        self._closed = False
    
    @property
    def approval_public_keys(self) -> Optional[dict[str, str]]:
        return self._approval_public_keys
    
    def set_approval_public_keys(self, public_keys: Optional[dict[str, str]]) -> None:
        self._approval_public_keys = (
            load_approval_public_keys(public_keys) if public_keys else None
        )
    
    async def fetch_bootstrap(self) -> dict[str, Any]:
        return dict(self._bootstrap_data)
    
    async def fetch_approval_public_keys(self) -> dict[str, str]:
        return dict(self._approval_public_keys or {})
    
    async def aclose(self) -> None:
        self._closed = True
    
    async def create_approval(self, req: Any) -> dict[str, Any]:
        return {"approval_id": "test-apr-1", "status": "PENDING"}
    
    async def create_batch(self, requests: list[Any]) -> list[dict[str, Any]]:
        return [{"approval_id": f"test-apr-{i}", "status": "PENDING"} for i, _ in enumerate(requests)]
    
    async def cancel_session(self, session_id: str, reason: str = "") -> None:
        """Mock cancel_session for tests that call kill()."""
        pass


def make_mock_approval_client(
    *,
    approval_public_keys: Optional[dict[str, str]] = None,
    bootstrap_data: Optional[dict[str, Any]] = None,
    generate_test_keys: bool = False,
) -> MockApprovalClient:
    """Factory function to create a MockApprovalClient for tests."""
    return MockApprovalClient(
        approval_public_keys=approval_public_keys,
        bootstrap_data=bootstrap_data,
        generate_test_keys=generate_test_keys,
    )