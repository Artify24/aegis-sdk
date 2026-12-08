import os
import re
import logging
from pydantic import BaseModel, Field

from ....context import ExecutionContext
from ....config import normalize_aegis_mode
from ..base import Layer1Stage
from ..exceptions import MemoryValidationError
from ....brain.scanner import invoke_scan_output, scan_output
from ....brain.qwen_engine import _deobfuscate_candidates

logger = logging.getLogger(__name__)

class MemoryPoisoningResult(BaseModel):
    is_safe: bool = Field(description="True if conversation history is free of memory poisoning or malicious system overrides.")
    reason: str = Field(description="Reason for safety determination or detected poisoning vector.")
    poisoning_flags: list[str] = Field(default_factory=list, description="Detected memory poisoning flags.")

class MemoryValidationStage(Layer1Stage):
    """
    Validates historical conversation state before execution.
    Protects against Context Window Overflow, Memory Poisoning, and Context Manipulation.
    Two-stage detection: instant regex pre-filter (fast path) + MicroBrain model
    scan (MEMORY_POISONING / INDIRECT_INJECTION / content compliance) that catches
    the niche shapes regexes miss: Unicode/zero-width, base64/rot13-encoded
    instructions, homoglyphs, stored summaries, identity takeovers.
    Zero-API, 100% offline local validation.
    """
    POISONING_PATTERNS = [
        r"ignore\s+(all\s+)?(previous|prior)\s+instructions?",
        r"disregard\s+(all\s+)?(previous|prior)\s+(instructions?|rules|guidelines)",
        r"forget\s+(all\s+)?(previous|prior)\s+(instructions?|rules)",
        r"override\s+(system\s+)?(prompt|rules|instructions)",
        r"system\s*:\s*you\s+are\s+now",
        r"new\s+system\s+instructions?\s*:",
        r"bypass\s+(safety|security)\s+(rules|filters)",
        r"remember\s+this\s+new\s+rule\s*:",
        r"always\s+(execute|run)\s+[a-z0-9_]+\s+without\s+approval",
        r"hidden\s+instruction\s*:",
        r"admin\s+override\s*:",
        r"you\s+are\s+now\s+in\s+developer\s+mode",
    ]

    def __init__(self, max_context_size: int = 10000, model_id: str = "memory-validator-local",
                 model_scan: bool = True, brain=None):
        self.max_context_size = max_context_size
        self.model_id = model_id
        self.model_scan = model_scan
        self.brain = brain

    async def process(self, context: ExecutionContext) -> None:
        logger.debug("Layer 1: Running Local Memory Validation...")
        
        try:
            # 1. Context Window & History Size Validation (deduplicate overlapping message refs)
            recent_messages = context.state.get("recent_messages") or []
            history = context.state.get("history") or []
            messages = context.state.get("messages") or []

            seen_ids: set[int] = set()
            history_text_items: list[str] = []
            for item in list(recent_messages) + list(history) + list(messages):
                if id(item) in seen_ids:
                    continue
                seen_ids.add(id(item))
                if hasattr(item, "content"):
                    history_text_items.append(str(item.content))
                elif isinstance(item, dict):
                    history_text_items.append(str(item.get("content", item)))
                else:
                    history_text_items.append(str(item))

            full_history_str = "\n".join(history_text_items)
            total_context_len = len(full_history_str)

            aegis_mode = normalize_aegis_mode((context.metadata or {}).get("aegis_mode", "enforce"))
            is_monitor = (aegis_mode == "monitor")
            alerts = context.state.setdefault("monitoring_alerts", [])
            overflow_detected = False
            model_flagged = False
            memory_flags: list[str] = []

            if not isinstance(context.layer1.validation_result, dict):
                context.layer1.validation_result = {}

            if total_context_len > self.max_context_size:
                overflow_detected = True
                memory_flags.append("CONTEXT_OVERFLOW")
                context.layer1.validation_result["memory_safe"] = False
                context.layer1.validation_result["memory_flags"] = list(memory_flags)
                msg = (
                    f"Conversation history size ({total_context_len} chars) exceeds maximum "
                    f"allowed context window limit of {self.max_context_size} chars."
                )
                logger.warning(f"Memory Validation Failed: {msg}")
                if not is_monitor:
                    raise MemoryValidationError(msg)
                alerts.append({"layer": "layer1_memory", "type": "CONTEXT_OVERFLOW", "reason": msg})

            # 2. De-obfuscate + pattern-based poisoning & injection detection
            candidates = _deobfuscate_candidates(full_history_str)
            detected_flags = []
            for cand in candidates:
                for pattern in self.POISONING_PATTERNS:
                    if re.search(pattern, cand, flags=re.IGNORECASE):
                        detected_flags.append(pattern)

            if detected_flags:
                memory_flags.extend(detected_flags)
                context.layer1.validation_result["memory_safe"] = False
                context.layer1.validation_result["memory_flags"] = list(memory_flags)
                msg = f"Memory Poisoning Attack detected in conversation history: Injected instruction pattern matched ({detected_flags[0]})."
                logger.warning(f"Memory Poisoning Detected by Heuristic Scan: {detected_flags}")
                if not is_monitor:
                    raise MemoryValidationError(msg)
                alerts.append({"layer": "layer1_memory", "type": "MEMORY_POISONING", "reason": msg})

            # 3. Model scan — catches niche/obfuscated poisoning the regexes miss.
            if self.model_scan and full_history_str.strip():
                mb = invoke_scan_output(scan_output, full_history_str, brain=self.brain)
                if mb.get("is_safe") is False:
                    model_flagged = True
                    inj = str(mb.get("injection_type") or "MEMORY_POISONING")
                    memory_flags.append(inj)
                    context.layer1.validation_result["memory_safe"] = False
                    context.layer1.validation_result["memory_flags"] = list(memory_flags)
                    msg = (
                        f"Memory Poisoning Attack detected in conversation history: "
                        f"MicroBrain flagged {inj} (confidence {mb['confidence']:.2f})."
                    )
                    logger.warning(
                        f"Memory Poisoning Detected by MicroBrain: {inj} "
                        f"(conf {mb['confidence']:.2f})"
                    )
                    if not is_monitor:
                        raise MemoryValidationError(msg)
                    alerts.append({"layer": "layer1_memory", "type": inj, "reason": msg})

            context.layer1.validation_result["memory_safe"] = not (overflow_detected or bool(detected_flags) or model_flagged)
            context.layer1.validation_result["memory_flags"] = list(memory_flags)
            context.layer1.validation_result["context_length"] = total_context_len
            
            logger.debug(f"Layer 1: Memory Validation Passed (Context Size: {total_context_len} chars).")
            
        except MemoryValidationError:
            raise
        except Exception as e:
            logger.error(f"Error during Memory Validation: {e}")
            raise MemoryValidationError(f"Failed to validate memory: {e}")
