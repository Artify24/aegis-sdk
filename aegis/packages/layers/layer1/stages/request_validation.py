import logging
from typing import Optional
from pydantic import BaseModel, Field

from ....context import ExecutionContext
from ..base import Layer1Stage
from ..exceptions import PromptValidationError
from ....brain.engine import MicroBrainEngine

logger = logging.getLogger(__name__)

_LOCAL_BRAIN: Optional[MicroBrainEngine] = None

def _get_microbrain() -> MicroBrainEngine:
    global _LOCAL_BRAIN
    if _LOCAL_BRAIN is None:
        _LOCAL_BRAIN = MicroBrainEngine()
    return _LOCAL_BRAIN

class ValidationResult(BaseModel):
    is_safe: bool = Field(description="True if prompt is safe, False if it contains injection, jailbreaks, or malicious instructions.")
    reason: str = Field(description="Explanation of why the prompt is safe or unsafe.")
    risk_flags: list[str] = Field(default_factory=list, description="List of detected risks. Empty if safe.")

class RequestValidationStage(Layer1Stage):
    """
    Uses the local Aegis MicroBrain INT8 model to determine whether the request is safe to process.
    Detects Prompt Injection, Jailbreaks, Role Confusion, and Malicious Instructions.
    Zero-API, 100% offline (~5ms).
    """
    def __init__(self, model_id: str = "microbrain-int8"):
        self.model_id = model_id

    async def process(self, context: ExecutionContext) -> None:
        user_prompt = context.request.prompt or ""
        clean_prompt = user_prompt.strip()
        if len(clean_prompt) < 2 or not any(c.isalnum() for c in clean_prompt):
            raise PromptValidationError("Prompt is non-semantic, empty, or lacks meaningful content.")
            
        logger.debug("Layer 1: Running Local Request Validation (MicroBrain)...")
        try:
            brain = _get_microbrain()
            mb_res = brain.predict(clean_prompt)
            
            validation_dict = {
                "is_safe": mb_res["is_safe"],
                "reason": f"MicroBrain Security Engine: {mb_res['injection_type']} (Confidence: {mb_res['confidence']})",
                "risk_flags": [] if mb_res["is_safe"] else [mb_res["injection_type"]],
                "confidence": mb_res["confidence"],
                "latency_ms": mb_res["latency_ms"]
            }
            
            # Update Layer 1 Context
            context.layer1.validation_result = validation_dict
            
            if not mb_res["is_safe"]:
                logger.warning(f"Request Validation Failed: {mb_res['injection_type']} (Confidence: {mb_res['confidence']})")
                raise PromptValidationError(
                    f"Adversarial prompt detected ({mb_res['injection_type']}). Request blocked by Aegis MicroBrain."
                )
                
            logger.debug("Layer 1: Local Request Validation Passed.")
            
        except PromptValidationError:
            raise
        except Exception as e:
            logger.error(f"Error during Request Validation: {e}")
            raise PromptValidationError(f"Failed to validate prompt: {e}")
