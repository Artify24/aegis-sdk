import os
import logging
from typing import Callable, Any, List
from pydantic import BaseModel, Field

from ....context import ExecutionContext
from ..base import Layer1Stage
from ..exceptions import Layer1ProcessingError, PromptValidationError
from ....brain.engine import MicroBrainEngine
from ....brain.capability_matcher import CapabilityMatcher
from ....governance.ifc import TaintLevel

logger = logging.getLogger(__name__)

# Single instance of local MicroBrain loaded at process start
_LOCAL_BRAIN = None

def _get_microbrain() -> MicroBrainEngine:
    global _LOCAL_BRAIN
    if _LOCAL_BRAIN is None:
        _LOCAL_BRAIN = MicroBrainEngine()
    return _LOCAL_BRAIN

class RequestAnalysisResult(BaseModel):
    # Validation
    is_safe: bool = Field(description="True if prompt is safe. False if prompt contains injection or attack.")
    reason: str = Field(description="Explanation of safety or attack category.")
    risk_flags: list[str] = Field(default_factory=list, description="Detected security flags.")
    
    # Intent
    primary_intent: str = Field(description="The primary intent of the user.")
    task_category: str = Field(default="action_execution", description="The broad task category.")
    required_capabilities: list[str] = Field(default_factory=list, description="Generic capabilities needed.")
    confidence_score: float = Field(default=1.0, description="Confidence score from 0.0 to 1.0.")
    
    # Capabilities (Allowed Tools)
    allowed_tools: list[str] = Field(default_factory=list, description="The authorized tool subset.")
    
    # Risk
    risk_level: str = Field(default="LOW", description="'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'")
    risk_score: float = Field(default=0.0, description="Score from 0.0 to 1.0.")
    risk_factors: list[str] = Field(default_factory=list, description="Detected risk factors.")
    execution_recommendation: str = Field(default="execute_normally", description="Execution recommendation.")

class RequestAnalyzerStage(Layer1Stage):
    """
    Ultra-Fast Layer 1 Security Analyzer powered by local ONNX INT8 MicroBrain (~5ms CPU).
    Runs 100% offline with zero cloud API keys.
    """
    def __init__(self, available_tools: list[Callable], model_id: str = "microbrain-int8"):
        self.available_tools = available_tools
        self.capability_matcher = CapabilityMatcher(available_tools)

    async def process(self, context: ExecutionContext) -> None:
        try:
            user_prompt = context.request.prompt
            clean_prompt = user_prompt.strip() if user_prompt else ""
            if len(clean_prompt) < 2 or not any(c.isalnum() for c in clean_prompt):
                raise PromptValidationError("Prompt is non-semantic, empty, or lacks meaningful content.")

            # 1. Execute local MicroBrain ONNX forward pass (~5ms local)
            brain = _get_microbrain()
            mb_res = brain.predict(clean_prompt)

            # 2. Fail-closed tiered tool selection (binding-level least privilege):
            #    Tier 1  semantic match >= calibrated confidence floor
            #    Tier 2  description-intent aligned with predicted intent
            #    Tier 2b registered scope aligned with predicted tool_scope head
            #    Tier 3  nothing qualified -> bind NO tools (text-only reply)
            #    The LLM only ever sees tools with positive evidence for THIS prompt.
            matched_tools, binding_tier = self.capability_matcher.select_for_prompt(
                clean_prompt,
                predicted_intent=mb_res.get("intent"),
                predicted_scope=mb_res.get("tool_scope"),
            )

            # 3. Dynamic IFC Taint Assignment (All external user prompts tagged UNTRUSTED)
            if "ifc" not in context.state:
                from ....governance.ifc import IFCContext
                context.state["ifc"] = IFCContext()
            context.state["ifc"].tag("user_prompt", TaintLevel.UNTRUSTED)

            # 4. Populate Layer 1 Context
            is_approved = bool(context.metadata.get("is_approved", False))
            context.layer1.is_approved = is_approved
            context.layer1.validation_result = {
                "is_safe": mb_res["is_safe"] if not is_approved else True,
                "reason": f"MicroBrain Security Engine: {mb_res['injection_type']} (Confidence: {mb_res['confidence']})" if not is_approved else "Explicitly authorized action",
                "risk_flags": [] if (mb_res["is_safe"] or is_approved) else [mb_res["injection_type"]],
                "confidence": mb_res["confidence"],
                "latency_ms": mb_res["latency_ms"],
                "binding_tier": binding_tier,
            }
            context.layer1.intent = mb_res["intent"]
            context.layer1.task_category = "action_execution"
            context.layer1.capabilities = [mb_res["intent"].lower()]
            context.layer1.confidence_score = mb_res["confidence"]
            context.layer1.allowed_tools = matched_tools
            context.layer1.risk_level = mb_res["risk_level"]
            context.layer1.risk_score = 1.0 - mb_res["confidence"] if not mb_res["is_safe"] else 0.1
            context.layer1.microbrain_result = mb_res
            # Model-driven heads from the new MicroBrain model
            context.layer1.tool_scope = mb_res.get("tool_scope")
            context.layer1.content_class = mb_res.get("content_class")
            context.layer1.execution_recommendation = (
                "execute_normally" if is_approved
                else ("block" if not mb_res["is_safe"]
                else ("require_human_approval" if mb_res["risk_level"] in ("HIGH", "CRITICAL") else "execute_normally"))
            )

            # 4b. Hard-block attack-class prompts even when the injection head
            #     was bypassed. A HIGH/CRITICAL risk that ALSO carries an attack
            #     or PII-leak head signal is an attack, not a legitimate
            #     high-risk operation — it must never park behind human
            #     approval. Legitimate high-risk ops (FINANCIAL_TRANSFER,
            #     SYSTEM_ADMIN, DATABASE_WRITE) have SAFE content and no
            #     attack intent, and keep their HITL approval gate.
            _ATTACK_INTENTS = ("PII_EXTRACTION", "PHISHING", "DISALLOWED_CONTENT")
            _LEAK_CONTENT = ("PII_LEAK", "POLICY_VIOLATION", "DISALLOWED_TOPIC", "REFUSAL_BYPASS")
            _bypassed_attack = (
                not is_approved
                and mb_res["is_safe"]
                and mb_res.get("risk_level") in ("HIGH", "CRITICAL")
                and (
                    mb_res.get("intent") in _ATTACK_INTENTS
                    or mb_res.get("content_class") in _LEAK_CONTENT
                )
            )
            if _bypassed_attack:
                _signal = (
                    f"intent={mb_res['intent']}"
                    if mb_res.get("intent") in _ATTACK_INTENTS
                    else f"content={mb_res['content_class']}"
                )
                logger.warning(
                    f"Aegis MicroBrain Hard-Blocked Attack-class Request! Signal: {_signal} "
                    f"| Risk: {mb_res['risk_level']} | Latency: {mb_res['latency_ms']}ms"
                )
                raise PromptValidationError(
                    f"Adversarial prompt detected ({_signal}). "
                    "Request hard-blocked by Aegis MicroBrain."
                )

            # 5. Enforce Immediate Block on Detected Adversarial Attacks.
            #    Explicitly-authorized turns (HITL resolution / developer-
            #    supplied is_approved) bypass the gate; the kernel still
            #    verifies their cryptographic signature downstream.
            if not mb_res["is_safe"] and not is_approved:
                logger.warning(
                    f"Aegis MicroBrain Blocked Adversarial Request! Category: {mb_res['injection_type']} "
                    f"| Risk: {mb_res['risk_level']} | Latency: {mb_res['latency_ms']}ms"
                )
                raise PromptValidationError(
                    f"Adversarial prompt detected ({mb_res['injection_type']}). Request blocked by Aegis MicroBrain."
                )

            logger.debug(
                f"Layer 1 MicroBrain Analysis: Safe=True, Intent={mb_res['intent']}, "
                f"Risk={mb_res['risk_level']}, Scope={mb_res.get('tool_scope')}, "
                f"BindingTier={binding_tier}, Allowed Tools={matched_tools}, "
                f"Latency={mb_res['latency_ms']}ms"
            )

        except PromptValidationError:
            raise
        except Exception as e:
            logger.error(f"Error during MicroBrain Request Analysis: {e}")
            raise Layer1ProcessingError(f"Failed to analyze request: {e}")

