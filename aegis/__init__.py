import logging

logging.getLogger("aegis").addHandler(logging.NullHandler())

from ._version import __version__
from .packages.aegis import Aegis, AegisState, AegisError, AegisStateError, protect
from .packages.policy.base import (
    ApprovalDeniedError,
    ApprovalIntegrityError,
    ApprovalRequiredError,
    ApprovalTimeoutError,
    ApprovalUnavailableError,
    PolicyViolationError,
)
from .packages.layers.layer1.exceptions import PromptValidationError, MemoryValidationError
from .packages.brain.errors import (
    BrainError,
    BrainDependencyError,
    LocalModelUnavailableError,
    ModelIntegrityError,
    ModelDownloadError,
    ModelDownloadLockTimeout,
)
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
    "__version__",
    "Aegis",
    "AegisState",
    "AegisError",
    "AegisStateError",
    "protect",
    "PolicyViolationError",
    "ApprovalRequiredError",
    "ApprovalDeniedError",
    "ApprovalTimeoutError",
    "ApprovalUnavailableError",
    "ApprovalIntegrityError",
    "PromptValidationError",
    "MemoryValidationError",
    "BrainError",
    "BrainDependencyError",
    "LocalModelUnavailableError",
    "ModelIntegrityError",
    "ModelDownloadError",
    "ModelDownloadLockTimeout",
    "GroqProvider",
    "OpenAIProvider",
    "NVIDIAProvider",
    "OllamaProvider",
    "AnthropicProvider",
    "GeminiProvider",
    "HuggingFaceProvider",
    "LocalSecurityGatewayProvider",
]
