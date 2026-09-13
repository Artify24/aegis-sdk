import logging
from typing import Callable, List, Any
from pydantic import BaseModel, Field

from ....context import ExecutionContext
from ..base import Layer1Stage
from ..exceptions import Layer1ProcessingError
from ....brain.capability_matcher import CapabilityMatcher

logger = logging.getLogger(__name__)

class CapabilityResult(BaseModel):
    allowed_tools: list[str] = Field(description="The exact names of the tools that are strictly necessary for the request.")
    reason: str = Field(default="Matched via local CapabilityMatcher", description="Reasoning for tool selection.")

class CapabilityDetectorStage(Layer1Stage):
    """
    Determines the minimum capabilities and tools required for the request.
    Uses the local CapabilityMatcher (<0.5ms CPU) to map user requests to authorized tools.
    Zero-API, 100% offline.
    """
    def __init__(self, available_tools: list[Callable], model_id: str = "capability-matcher-local"):
        self.available_tools = available_tools or []
        self.matcher = CapabilityMatcher(self.available_tools)

    async def process(self, context: ExecutionContext) -> None:
        logger.debug("Layer 1: Running Local Capability Detection...")
        
        if not self.available_tools:
            context.layer1.allowed_tools = []
            return
            
        try:
            prompt = context.request.prompt or ""
            matched_tools = self.matcher.match(prompt)
            context.layer1.allowed_tools = matched_tools
            logger.debug(f"Layer 1: Capability Detection Complete. Allowed Tools: {matched_tools}")
            
        except Exception as e:
            logger.error(f"Error during Capability Detection: {e}")
            raise Layer1ProcessingError(f"Failed to detect capabilities: {e}")
