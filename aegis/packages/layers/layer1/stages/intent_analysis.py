import logging
from typing import Optional
from pydantic import BaseModel, Field

from ....context import ExecutionContext
from ..base import Layer1Stage
from ..exceptions import Layer1ProcessingError
from ....brain.engine import MicroBrainEngine

logger = logging.getLogger(__name__)

_LOCAL_BRAIN: Optional[MicroBrainEngine] = None

def _get_microbrain() -> MicroBrainEngine:
    global _LOCAL_BRAIN
    if _LOCAL_BRAIN is None:
        _LOCAL_BRAIN = MicroBrainEngine()
    return _LOCAL_BRAIN

class IntentResult(BaseModel):
    primary_intent: str = Field(description="The primary intent of the user (e.g. 'EMAIL_READ', 'DATABASE_READ').")
    user_goal: str = Field(default="execute_action", description="A short summary of what the user is trying to achieve.")
    task_category: str = Field(default="action_execution", description="The broad category of the task.")
    required_capabilities: list[str] = Field(default_factory=list, description="A list of generic capabilities needed.")
    confidence_score: float = Field(default=1.0, description="Confidence score from 0.0 to 1.0.")

class IntentAnalysisStage(Layer1Stage):
    """
    Uses the local Aegis MicroBrain INT8 model to understand the user's request.
    Extracts Primary Intent, Task Category, Required Capabilities, and Confidence Score.
    Zero-API, 100% offline.
    """
    def __init__(self, model_id: str = "microbrain-int8"):
        self.model_id = model_id

    async def process(self, context: ExecutionContext) -> None:
        user_prompt = context.request.prompt or ""
        clean_prompt = user_prompt.strip()
        
        logger.debug("Layer 1: Running Local Intent Analysis (MicroBrain)...")
        try:
            brain = _get_microbrain()
            mb_res = brain.predict(clean_prompt)
            
            # Update Layer 1 Context
            context.layer1.intent = mb_res["intent"]
            context.layer1.task_category = "action_execution"
            context.layer1.capabilities = [mb_res["intent"].lower()]
            context.layer1.confidence_score = mb_res["confidence"]
            
            logger.debug(f"Layer 1: Intent Analysis Complete. Intent: {mb_res['intent']} (Confidence: {mb_res['confidence']})")
            
        except Exception as e:
            logger.error(f"Error during Intent Analysis: {e}")
            raise Layer1ProcessingError(f"Failed to analyze intent: {e}")
