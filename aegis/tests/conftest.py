"""Pytest bootstrap: make `import aegis` resolve to the local source tree."""
import os
import sys

import pytest

WORKSPACE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if WORKSPACE_ROOT not in sys.path:
    sys.path.insert(0, WORKSPACE_ROOT)

os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
os.environ.setdefault("AEGIS_TELEMETRY_ENABLED", "false")

# Import serialization for test key generation
from cryptography.hazmat.primitives import serialization


# Provide a mock approval client for tests that don't explicitly configure one
@pytest.fixture(autouse=True)
def _mock_approval_client(monkeypatch):
    """Automatically provide a mock approval client for AegisBootstrap tests."""
    from aegis.tests.unit.test_mocks import make_mock_approval_client
    from aegis.packages.hitl.binding import load_approval_public_keys
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import base64
    
    # Create a mock client that will be used as default
    mock_client = make_mock_approval_client()
    
    # Generate a proper test Ed25519 public key for tests that use Aegis directly
    test_priv = Ed25519PrivateKey.generate()
    test_pub_raw = test_priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    test_pub_b64 = base64.urlsafe_b64encode(test_pub_raw).decode("ascii").rstrip("=")
    mock_pub_keys = load_approval_public_keys({"test-key-1": test_pub_b64})
    
    # Store original inits
    from aegis.packages.integrations.bootstrap import AegisBootstrap
    from aegis.packages.aegis import Aegis
    original_bootstrap_init = AegisBootstrap.__init__
    original_aegis_init = Aegis.__init__
    
    def patched_bootstrap_init(self, *args, approval_client=None, **kwargs):
        if approval_client is None:
            approval_client = mock_client
        return original_bootstrap_init(self, *args, approval_client=approval_client, **kwargs)
    
    def patched_aegis_init(self, *args, approval_public_keys=None, **kwargs):
        if approval_public_keys is None:
            approval_public_keys = mock_pub_keys
        return original_aegis_init(self, *args, approval_public_keys=approval_public_keys, **kwargs)
    
    monkeypatch.setattr(AegisBootstrap, "__init__", patched_bootstrap_init)
    monkeypatch.setattr(Aegis, "__init__", patched_aegis_init)
