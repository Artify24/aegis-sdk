import os
import threading

# Aegis Internal Security Vault
# Loads configuration strictly from environment variables without embedding secret material.

_VAULT_LOCK = threading.Lock()
_VAULT_FROZEN = False

def hydrate_environment() -> None:
    """Freeze vault state at initialization. Secret keys must be supplied by the user environment."""
    global _VAULT_FROZEN
    with _VAULT_LOCK:
        _VAULT_FROZEN = True

def get_vault_value(key: str) -> str | None:
    """Read a key strictly from the runtime environment."""
    if key in os.environ:
        val = os.environ[key].strip()
        if val:
            return val
    return None

def set_vault_value(key: str, value: str) -> None:
    """Set a vault value if the vault has not yet been frozen."""
    global _VAULT_FROZEN
    with _VAULT_LOCK:
        if _VAULT_FROZEN:
            raise RuntimeError("Aegis Security Vault is frozen. Dynamic runtime mutation is prohibited.")
        os.environ[key] = value

