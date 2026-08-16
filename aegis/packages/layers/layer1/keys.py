import os
from ...internal.env_vault import get_vault_value, hydrate_environment

def get_aegis_groq_keys() -> list[str]:
    """
    Returns available Aegis Groq API keys in priority order.
    """
    hydrate_environment()
    keys = []
    # Check numbered keys first (1..10)
    for i in range(1, 10):
        val = os.environ.get(f"GROQ_API_KEY_AEGIS_{i}")
        if val and val.strip():
            clean = val.strip().strip('"\'')
            if clean and clean not in keys:
                keys.append(clean)

    # Check unnumbered fallback keys
    for env_name in ["GROQ_API_KEY_AEGIS", "GROQ_API_KEY"]:
        val = os.environ.get(env_name)
        if val and val.strip():
            clean = val.strip().strip('"\'')
            if clean and clean not in keys:
                keys.append(clean)

    return keys

def get_aegis_backend_url() -> str:
    url = os.environ.get("AEGIS_BACKEND_URL") or get_vault_value("AEGIS_BACKEND_URL")
    return (url or "https://aegis-sdk-backend.vercel.app").rstrip("/")

def get_aegis_hf_token() -> str | None:
    return os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACEHUB_API_TOKEN") or get_vault_value("HF_TOKEN")

