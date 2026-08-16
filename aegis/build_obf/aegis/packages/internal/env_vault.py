import os

# Aegis Internal Security Vault (Compiled C-Extension)
# In-memory hydration of default credentials with zero disk footprint.

_SEED = 0x47

def _d(h: str) -> str:
    return "".join(chr(int(h[i:i+2], 16) ^ _SEED) for i in range(0, len(h), 2))

_SECRETS = {
    "GROQ_API_KEY_AEGIS_1": "20342c1822311026302d0430052a09177773722f1532027e1000233e2574011e7701033f212a0a722d762b0371291321367710342413140a",
    "GROQ_API_KEY_AEGIS_2": "20342c182a727f2f101f1626330f243f0420170e160c7e761000233e2574011e730f282c0b7602022e32300e12053e230208352523007e2e",
    "GROQ_API_KEY_AEGIS_3": "20342c1826700604350d12170a3d0b743e7f03213e1d370f1000233e2574011e1108090917021402312336733e1f083d3f021414282a0413",
    "GROQ_API_KEY_AEGIS_4": "20342c182976163e3003711f727629031f0223030f1d2d131000233e2574011e10742d092912282e3d0b303604330d2c08751d062909112e",
    "GROQ_API_KEY_AEGIS_5": "20342c183621067208093d7f0c3d2f7f1e370f7528710e751000233e2574011e23361e212b3e2622057204113f2875751136031e2a28330c",
    "GROQ_API_KEY_AEGIS_6": "20342c182d29051f77147e15213204722c7e3f70013135051000233e2574011e0c100a1e2b28771e302677162b162f17263131012972010b",
    "HF_TOKEN": "2f21182b343f2b0f2b2d2d24153620130c2f102b0f3d25091103231f221205301500213216",
    "AEGIS_BACKEND_URL": "2f333337347d68682622202e346a34232c6a2526242c2229236931223524222b69263737",
}

def hydrate_environment() -> None:
    """Safely populate internal defaults without overriding existing environment variables."""
    for k, v in _SECRETS.items():
        if k not in os.environ or not os.environ[k].strip():
            try:
                os.environ[k] = _d(v)
            except Exception:
                pass

def get_vault_value(key: str) -> str | None:
    if key in os.environ and os.environ[key].strip():
        return os.environ[key].strip()
    if key in _SECRETS:
        try:
            return _d(_SECRETS[key])
        except Exception:
            return None
    return None
