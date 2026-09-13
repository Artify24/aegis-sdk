import os
from ...internal.env_vault import get_vault_value, hydrate_environment

def get_aegis_groq_keys() -> list[str]:
    """
    Returns available Groq API key(s) from standard environment.
    """
    hydrate_environment()
    val = os.environ.get("GROQ_API_KEY") or get_vault_value("GROQ_API_KEY")
    if val and val.strip():
        clean = val.strip().strip('"\'')
        if clean:
            return [clean]
    return []

def get_aegis_backend_url() -> str:
    url = os.environ.get("AEGIS_BACKEND_URL") or get_vault_value("AEGIS_BACKEND_URL")
    return (url or "https://aegis-sdk-backend.vercel.app").rstrip("/")

def get_aegis_hf_token() -> str | None:
    return os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACEHUB_API_TOKEN") or get_vault_value("HF_TOKEN")

