import os

def get_aegis_groq_keys() -> list[str]:
    """
    Returns a pool of available Aegis Groq API keys in priority order:
    1. GROQ_API_KEY_AEGIS_1, GROQ_API_KEY_AEGIS_2, GROQ_API_KEY_AEGIS_3...
    2. GROQ_API_KEY_AEGIS
    3. GROQ_API_KEY
    """
    keys = []
    # Check numbered keys first (1, 2, 3...)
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
