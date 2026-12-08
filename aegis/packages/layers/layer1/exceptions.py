class Layer1ProcessingError(Exception):
    """Base exception for all Layer 1 processing errors."""
    pass


class PromptValidationError(Layer1ProcessingError):
    """Raised when the prompt fails safety, integrity, or injection validation."""
    def __init__(
        self,
        message: str,
        *,
        security_block_id: str | None = None,
        injection_type: str | None = None,
        prompt_hash: str | None = None,
    ):
        self.security_block_id = security_block_id
        self.injection_type = injection_type
        self.prompt_hash = prompt_hash
        super().__init__(message)


class MemoryValidationError(Layer1ProcessingError):
    """Raised when the conversation history is poisoned, manipulated, or unsafe."""
    pass
