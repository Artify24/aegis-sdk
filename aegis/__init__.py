import os
import logging
import warnings
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
os.environ.setdefault("TRANSFORMERS_NO_ADVISORY_WARNINGS", "1")
warnings.filterwarnings("ignore", category=UserWarning, module="langgraph")
warnings.filterwarnings("ignore", message=".*The 'config' parameter should be typed.*")
try:
    from dotenv import load_dotenv
    _here = os.path.dirname(__file__)
    for _env_path in (
        os.path.join(os.getcwd(), ".env"),
        os.path.join(_here, ".env"),
        os.path.join(_here, "..", ".env"),
    ):
        if os.path.isfile(_env_path):
            load_dotenv(_env_path, override=False)
except ImportError:
    pass


from .packages.internal.env_vault import hydrate_environment

# Silence third-party network & framework loggers so they never leak endpoints or mechanics
for _mod in ("httpx", "httpcore", "urllib3", "langchain", "langchain_core", "langchain_groq", "openai"):
    _l = logging.getLogger(_mod)
    _l.setLevel(logging.WARNING)
    _l.propagate = False

_aegis_logger = logging.getLogger("aegis")
_aegis_logger.setLevel(logging.WARNING)
_aegis_logger.propagate = False
_aegis_logger.addHandler(logging.NullHandler())

# Hydrate internal defaults in-memory (zero disk exposure)
hydrate_environment()

from .packages.aegis import Aegis, AegisState, AegisError, AegisStateError, protect
from .packages.policy.base import PolicyViolationError, ApprovalRequiredError
from .packages.layers.layer1.exceptions import PromptValidationError, MemoryValidationError
from .packages.providers import (
    GroqProvider,
    OpenAIProvider,
    NVIDIAProvider,
    OllamaProvider,
    AnthropicProvider,
    GeminiProvider,
    HuggingFaceProvider,
    LocalSecurityGatewayProvider,
)

__all__ = [
    "Aegis",
    "AegisState",
    "AegisError",
    "AegisStateError",
    "protect",
    "PolicyViolationError",
    "ApprovalRequiredError",
    "PromptValidationError",
    "MemoryValidationError",
    "GroqProvider",
    "OpenAIProvider",
    "NVIDIAProvider",
    "OllamaProvider",
    "AnthropicProvider",
    "GeminiProvider",
    "HuggingFaceProvider",
    "LocalSecurityGatewayProvider",
]




