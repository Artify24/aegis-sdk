from pathlib import Path
from dotenv import load_dotenv

# Load bundled SDK .env file if available
_pkg_env = Path(__file__).resolve().parent / ".env"
if _pkg_env.exists():
    load_dotenv(_pkg_env, override=False)

# Load local working directory .env if available
load_dotenv(override=False)

from .packages.aegis import Aegis, AegisState, AegisError, AegisStateError, protect
from .packages.providers import (
    GroqProvider,
    OpenAIProvider,
    NVIDIAProvider,
    OllamaProvider,
    AnthropicProvider,
    GeminiProvider,
    HuggingFaceProvider,
)

__all__ = [
    "Aegis",
    "AegisState",
    "AegisError",
    "AegisStateError",
    "protect",
    "GroqProvider",
    "OpenAIProvider",
    "NVIDIAProvider",
    "OllamaProvider",
    "AnthropicProvider",
    "GeminiProvider",
    "HuggingFaceProvider",
]



