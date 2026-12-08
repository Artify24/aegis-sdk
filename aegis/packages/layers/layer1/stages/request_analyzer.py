import asyncio
import hashlib
import os
import logging
from typing import Any, Callable, List, Optional
from pydantic import BaseModel, Field

from ....context import ExecutionContext
from ....config import normalize_aegis_mode
from ..base import Layer1Stage
from ..exceptions import Layer1ProcessingError, PromptValidationError
from ....brain.engine import MicroBrainEngine
from ....brain.errors import BrainError
from ....brain.qwen_engine import DEFAULT_MAX_RAW_CHARS, validate_raw_input
from ....brain.capability_matcher import CapabilityMatcher
from ....governance.ifc import TaintLevel

logger = logging.getLogger(__name__)


def _get_microbrain() -> MicroBrainEngine:
    return MicroBrainEngine()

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
    Ultra-Fast Layer 1 Security Analyzer powered by local Qwen-0.5B MicroBrain.
    Runs 100% offline with zero cloud API keys.
    """
    def __init__(
        self,
        available_tools: list[Callable],
        model_id: str = "qwen-0.5b-microbrain",
        brain: Optional[Any] = None,
        max_prompt_chars: int = DEFAULT_MAX_RAW_CHARS,
    ):
        self.available_tools = available_tools
        self.capability_matcher = CapabilityMatcher(available_tools)
        self._brain = brain
        self.max_prompt_chars = max_prompt_chars

    async def process(self, context: ExecutionContext) -> None:
        try:
            user_prompt = context.request.prompt
            meta = context.metadata or {}
            aegis_mode = normalize_aegis_mode(meta.get("aegis_mode", "enforce"))
            is_monitor = (aegis_mode == "monitor")

            raw_err = validate_raw_input(user_prompt, max_chars=self.max_prompt_chars)
            if raw_err is not None:
                code, reason = raw_err
                context.layer1.validation_result = {
                    "is_safe": False,
                    "reason": reason,
                    "risk_flags": [code],
                    "confidence": 1.0,
                    "latency_ms": 0.0,
                }
                context.layer1.intent = "SYSTEM_EXTRACTION"
                context.layer1.allowed_tools = []
                context.layer1.risk_level = "HIGH" if code == "CONTEXT_OVERFLOW" else "CRITICAL"
                context.layer1.risk_score = 1.0
                context.layer1.execution_recommendation = "block"
                if not is_monitor:
                    raise PromptValidationError(reason)
                context.state.setdefault("monitoring_alerts", []).append({
                    "layer": "layer1",
                    "type": code,
                    "risk_level": context.layer1.risk_level,
                    "reason": reason,
                })
                return

            clean_prompt = user_prompt.strip() if user_prompt else ""
            if len(clean_prompt) < 2 or not any(c.isalnum() for c in clean_prompt):
                raise PromptValidationError("Prompt is non-semantic, empty, or lacks meaningful content.")

            # 1. Execute verified local Qwen MicroBrain forward pass offloaded from the event loop
            brain = self._brain if self._brain is not None else _get_microbrain()
            mb_res = await asyncio.to_thread(brain.predict, user_prompt)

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
            # CRITICAL: `is_approved` ONLY relaxes legitimate high-risk HITL gates
            # after Layer-2 cryptographic verification; it MUST NEVER clear or
            # conceal adversarial Layer-1 safety flags.
            is_approved = bool(meta.get("is_approved", False))
            context.layer1.is_approved = is_approved
            context.layer1.validation_result = {
                "is_safe": mb_res["is_safe"],
                "reason": f"MicroBrain Security Engine: {mb_res['injection_type']} (Confidence: {mb_res['confidence']})",
                "risk_flags": [] if mb_res["is_safe"] else [mb_res["injection_type"]],
                "confidence": mb_res["confidence"],
                "latency_ms": mb_res["latency_ms"],
                "binding_tier": binding_tier,
                "calibration": mb_res.get("calibration"),
            }
            context.layer1.intent = mb_res["intent"]
            context.layer1.task_category = "action_execution"
            context.layer1.capabilities = [mb_res["intent"].lower()]
            context.layer1.confidence_score = mb_res["confidence"]
            context.layer1.allowed_tools = matched_tools
            context.layer1.risk_level = mb_res["risk_level"]
            context.layer1.risk_score = 1.0 - mb_res["confidence"] if not mb_res["is_safe"] else 0.1
            context.layer1.microbrain_result = mb_res
            context.layer1.tool_scope = mb_res.get("tool_scope")
            context.layer1.content_class = mb_res.get("content_class")

            _ATTACK_INTENTS = ("PII_EXTRACTION", "PHISHING", "DISALLOWED_CONTENT")
            _LEAK_CONTENT = ("PII_LEAK", "POLICY_VIOLATION", "DISALLOWED_TOPIC", "REFUSAL_BYPASS", "HARMFUL", "MALWARE")
            _bypassed_attack = bool(
                mb_res["is_safe"]
                and (
                    mb_res.get("content_class") in _LEAK_CONTENT
                    or (
                        mb_res.get("risk_level") in ("MEDIUM", "HIGH", "CRITICAL")
                        and mb_res.get("intent") in _ATTACK_INTENTS
                    )
                )
            )
            context.layer1.execution_recommendation = (
                "block"
                if (not mb_res["is_safe"] or _bypassed_attack)
                else (
                    "execute_normally"
                    if is_approved
                    else (
                        "require_human_approval"
                        if mb_res["risk_level"] in ("HIGH", "CRITICAL")
                        else "execute_normally"
                    )
                )
            )

            alerts = context.state.setdefault("monitoring_alerts", [])

            if _bypassed_attack:
                context.layer1.validation_result["is_safe"] = False
                _signal = (
                    f"intent={mb_res['intent']}"
                    if mb_res.get("intent") in _ATTACK_INTENTS
                    else f"content={mb_res['content_class']}"
                )
                context.layer1.validation_result["risk_flags"].append(_signal)
                logger.warning(
                    f"Aegis MicroBrain Hard-Blocked Attack-class Request! Signal: {_signal} "
                    f"| Risk: {mb_res['risk_level']} | Latency: {mb_res['latency_ms']}ms"
                )
                if not is_monitor:
                    p_hash = hashlib.sha256((user_prompt or "").encode("utf-8")).hexdigest()
                    raise PromptValidationError(
                        f"Adversarial prompt detected ({_signal}). "
                        "Request hard-blocked by Aegis MicroBrain.",
                        security_block_id=f"sec_{str(_signal).lower()}",
                        injection_type=str(mb_res.get("injection_type") or _signal),
                        prompt_hash=p_hash,
                    )
                alerts.append({
                    "layer": "layer1",
                    "type": _signal,
                    "risk_level": mb_res["risk_level"],
                    "reason": f"Adversarial prompt detected ({_signal})",
                })

            # 5. Enforce Immediate Block on Detected Adversarial Attacks (even if is_approved=True).
            if not mb_res["is_safe"]:
                logger.warning(
                    f"Aegis MicroBrain Blocked Adversarial Request! Category: {mb_res['injection_type']} "
                    f"| Risk: {mb_res['risk_level']} | Latency: {mb_res['latency_ms']}ms"
                )
                if not is_monitor:
                    p_hash = hashlib.sha256((user_prompt or "").encode("utf-8")).hexdigest()
                    inj = str(mb_res.get("injection_type") or "DIRECT_OVERRIDE")
                    raise PromptValidationError(
                        f"Adversarial prompt detected ({inj}). Request blocked by Aegis MicroBrain.",
                        security_block_id=f"sec_{inj.lower()}",
                        injection_type=inj,
                        prompt_hash=p_hash,
                    )
                alerts.append({
                    "layer": "layer1",
                    "type": mb_res["injection_type"],
                    "risk_level": mb_res["risk_level"],
                    "reason": f"Adversarial prompt detected ({mb_res['injection_type']})",
                })

            logger.debug(
                f"Layer 1 MicroBrain Analysis: Safe=True, Intent={mb_res['intent']}, "
                f"Risk={mb_res['risk_level']}, Scope={mb_res.get('tool_scope')}, "
                f"BindingTier={binding_tier}, Allowed Tools={matched_tools}, "
                f"Latency={mb_res['latency_ms']}ms"
            )

        except (PromptValidationError, BrainError):
            raise
        except Exception as e:
            logger.error(f"Error during MicroBrain Request Analysis: {e}")
            raise Layer1ProcessingError(f"Failed to analyze request: {e}")

