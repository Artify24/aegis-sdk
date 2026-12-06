import os


def get_aegis_groq_keys() -> list[str]:
    """Return available Groq API key(s) from the environment."""
    val = os.environ.get("GROQ_API_KEY")
    if val and val.strip():
        clean = val.strip().strip("\"'")
        if clean:
            return [clean]
    return []


def get_aegis_backend_url() -> str:
    url = os.environ.get("AEGIS_BACKEND_URL")
    cleaned = url.strip() if url else ""
    return (cleaned or "https://aegis-sdk-backend.vercel.app").rstrip("/")


def get_aegis_hf_token() -> str | None:
    for key in ("HF_TOKEN", "HUGGINGFACEHUB_API_TOKEN"):
        val = os.environ.get(key)
        if val and val.strip():
            return val.strip()
    return None
