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

class RiskAssessment(BaseModel):
    risk_level: str = Field(description="One of: 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'")
    risk_score: float = Field(description="A score from 0.0 (safest) to 1.0 (most dangerous)")
    risk_factors: list[str] = Field(default_factory=list, description="List of detected risk factors.")
    execution_recommendation: str = Field(default="execute_normally", description="Recommended execution strategy.")

class RiskEngineStage(Layer1Stage):
    """
    Performs local risk assessment using the MicroBrain INT8 model and Layer 1 context.
    Zero-API, 100% offline.
    """
    def __init__(self, model_id: str = "microbrain-int8"):
        self.model_id = model_id

    async def process(self, context: ExecutionContext) -> None:
        logger.debug("Layer 1: Running Local Risk Assessment Engine...")
        try:
            # If risk_level was already computed by RequestAnalyzerStage / MicroBrain, use it
            risk_level = getattr(context.layer1, "risk_level", None)
            if not risk_level:
                brain = _get_microbrain()
                prompt = context.request.prompt or ""
                mb_res = brain.predict(prompt.strip())
                risk_level = mb_res.get("risk_level", "LOW")

            risk_level = str(risk_level).upper()
            
            # Map risk level to score and recommendation
            score_map = {"LOW": 0.1, "MEDIUM": 0.4, "HIGH": 0.75, "CRITICAL": 0.95}
            risk_score = score_map.get(risk_level, 0.1)
            
            recommendation = (
                "require_human_approval" if risk_level in ("HIGH", "CRITICAL")
                else "execute_normally"
            )
            
            context.layer1.risk_level = risk_level
            context.layer1.risk_score = risk_score
            context.layer1.risk_factors = [f"risk_level_{risk_level.lower()}"]
            context.layer1.execution_recommendation = recommendation
            
            logger.debug(f"Layer 1: Risk Engine Complete. Level: {risk_level} (Score: {risk_score})")
            
        except Exception as e:
            logger.error(f"Error during Risk Assessment: {e}")
            raise Layer1ProcessingError(f"Failed to assess risk: {e}")
