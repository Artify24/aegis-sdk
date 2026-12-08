import asyncio
import hashlib
import logging
from typing import Optional
from pydantic import BaseModel, Field

from ....context import ExecutionContext
from ..base import Layer1Stage
from ..exceptions import PromptValidationError
from ....brain.engine import MicroBrainEngine
from ....brain.qwen_engine import DEFAULT_MAX_RAW_CHARS, validate_raw_input

logger = logging.getLogger(__name__)


def _get_microbrain() -> MicroBrainEngine:
    return MicroBrainEngine()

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
    def __init__(self, model_id: str = "microbrain-int8", max_prompt_chars: int = DEFAULT_MAX_RAW_CHARS):
        self.model_id = model_id
        self.max_prompt_chars = max_prompt_chars

    async def process(self, context: ExecutionContext) -> None:
        user_prompt = context.request.prompt or ""
        raw_err = validate_raw_input(user_prompt, max_chars=self.max_prompt_chars)
        if raw_err is not None:
            _code, reason = raw_err
            raise PromptValidationError(reason)

        clean_prompt = user_prompt.strip()
        if len(clean_prompt) < 2 or not any(c.isalnum() for c in clean_prompt):
            raise PromptValidationError("Prompt is non-semantic, empty, or lacks meaningful content.")
            
        logger.debug("Layer 1: Running Local Request Validation (MicroBrain)...")
        try:
            brain = _get_microbrain()
            mb_res = await asyncio.to_thread(brain.predict, user_prompt)

            validation_dict = {
                "is_safe": mb_res["is_safe"],
                "reason": f"MicroBrain Security Engine: {mb_res['injection_type']} (Confidence: {mb_res['confidence']})",
                "risk_flags": [] if mb_res["is_safe"] else [mb_res["injection_type"]],
                "confidence": mb_res["confidence"],
                "latency_ms": mb_res["latency_ms"],
                "calibration": mb_res.get("calibration"),
            }

            # Update Layer 1 Context
            context.layer1.validation_result = validation_dict

            if not mb_res["is_safe"]:
                logger.warning(f"Request Validation Failed: {mb_res['injection_type']} (Confidence: {mb_res['confidence']})")
                p_hash = hashlib.sha256((user_prompt or "").encode("utf-8")).hexdigest()
                inj = str(mb_res.get("injection_type") or "DIRECT_OVERRIDE")
                raise PromptValidationError(
                    f"Adversarial prompt detected ({mb_res['injection_type']}). Request blocked by Aegis MicroBrain.",
                    security_block_id=f"sec_{inj.lower()}",
                    injection_type=inj,
                    prompt_hash=p_hash,
                )
                
            logger.debug("Layer 1: Local Request Validation Passed.")
            
        except PromptValidationError:
            raise
        except Exception as e:
            logger.error(f"Error during Request Validation: {e}")
            raise PromptValidationError(f"Failed to validate prompt: {e}")
