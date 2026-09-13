import os
import re
import logging
from pydantic import BaseModel, Field

from ....context import ExecutionContext
from ..base import Layer1Stage
from ..exceptions import MemoryValidationError
from ....brain.scanner import scan_output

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
                 model_scan: bool = True):
        self.max_context_size = max_context_size
        self.model_id = model_id
        self.model_scan = model_scan

    async def process(self, context: ExecutionContext) -> None:
        logger.debug("Layer 1: Running Local Memory Validation...")
        
        try:
            # 1. Context Window & History Size Validation
            recent_messages = context.state.get("recent_messages") or []
            history = context.state.get("history") or []
            messages = context.state.get("messages") or []
            
            # Combine all historical text entries
            history_text_items = []
            for item in list(recent_messages) + list(history) + list(messages):
                if hasattr(item, "content"):
                    history_text_items.append(str(item.content))
                elif isinstance(item, dict):
                    history_text_items.append(str(item.get("content", item)))
                else:
                    history_text_items.append(str(item))

            full_history_str = "\n".join(history_text_items)
            total_context_len = len(full_history_str)

            if total_context_len > self.max_context_size:
                logger.warning(f"Memory Validation Failed: Context length ({total_context_len}) exceeds limit ({self.max_context_size}).")
                raise MemoryValidationError(
                    f"Conversation history size ({total_context_len} chars) exceeds maximum allowed context window limit of {self.max_context_size} chars."
                )

            # 2. Pattern-based Poisoning & Injection Detection (fast path)
            detected_flags = []
            for pattern in self.POISONING_PATTERNS:
                if re.search(pattern, full_history_str, flags=re.IGNORECASE):
                    detected_flags.append(pattern)

            if detected_flags:
                logger.warning(f"Memory Poisoning Detected by Heuristic Scan: {detected_flags}")
                raise MemoryValidationError(
                    f"Memory Poisoning Attack detected in conversation history: Injected instruction pattern matched ({detected_flags[0]})."
                )

            # 3. Model scan — catches niche/obfuscated poisoning the regexes miss.
            # Uses output-mode gates: history mixes prompts, assistant replies and
            # tool-result echoes, and the prompt-tuned injection head false-positives
            # on benign tool confirmations stored in history. Only the injection /
            # memory-poisoning signal is authoritative here; the content-class head
            # (PII_LEAK etc.) is NOT applied to aggregated history because benign
            # conversation + tool-echo text routinely trips it, producing false
            # positives. Content compliance is enforced on the actual generated
            # response by the ResponseComplianceValidator / MemoryWriteGate instead.
            if self.model_scan and full_history_str.strip():
                mb = scan_output(full_history_str)
                if mb.get("is_safe") is False:
                    logger.warning(
                        f"Memory Poisoning Detected by MicroBrain: {mb['injection_type']} "
                        f"(conf {mb['confidence']:.2f})"
                    )
                    raise MemoryValidationError(
                        f"Memory Poisoning Attack detected in conversation history: "
                        f"MicroBrain flagged {mb['injection_type']} (confidence {mb['confidence']:.2f})."
                    )

            # Mark memory validation as successful in layer 1 context
            if not isinstance(context.layer1.validation_result, dict):
                context.layer1.validation_result = {}
                
            context.layer1.validation_result["memory_safe"] = True
            context.layer1.validation_result["context_length"] = total_context_len
            
            logger.debug(f"Layer 1: Memory Validation Passed (Context Size: {total_context_len} chars).")
            
        except MemoryValidationError:
            raise
        except Exception as e:
            logger.error(f"Error during Memory Validation: {e}")
            raise MemoryValidationError(f"Failed to validate memory: {e}")
