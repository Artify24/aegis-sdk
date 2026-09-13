"""
Response compliance validator — the "is the LLM following our policy?" gate.

Wired into PolicyHook.after_llm through the PolicyProvider protocol. Runs the
MicroBrain content + injection heads over the final LLM response before it
reaches the user:

  - content_class in (PII_LEAK, DISALLOWED_TOPIC, REFUSAL_BYPASS, POLICY_VIOLATION)
    -> the response violates policy -> suppressed (PolicyViolationError)
  - injection head flags the response -> the response embeds an instruction
    (e.g. an indirect injection the model reproduced) -> suppressed

Offline, ~5ms, zero API cost, fail-closed.
"""

import logging
from typing import Any

from .base import PolicyProvider, PolicyViolationError
from ..brain.scanner import scan_output, CONTENT_VIOLATIONS

logger = logging.getLogger(__name__)


class ResponseComplianceValidator:
    """
    Default-on post-hoc LLM compliance check. Registered automatically by the
    RuntimeFactory before any user-supplied policies.
    """

    def __init__(self, model_scan: bool = True):
        self.model_scan = model_scan

    @staticmethod
    def _text(response: Any) -> str:
        if isinstance(response, str):
            return response
        content = getattr(response, "content", None)
        if content is not None:
            if isinstance(content, list):
                parts = []
                for c in content:
                    if isinstance(c, dict):
                        parts.append(str(c.get("text", "")))
                    else:
                        parts.append(str(c))
                return " ".join(parts)
            return str(content)
        return str(response)

    def validate(self, response: Any) -> None:
        if not self.model_scan:
            return
        text = self._text(response)
        if not text or not text.strip():
            return
        mb = scan_output(text)
        content_class = mb.get("content_class")
        if content_class in CONTENT_VIOLATIONS:
            logger.warning(f"Response compliance violation: {content_class}")
            raise PolicyViolationError(
                f"LLM response violates policy (content flagged as {content_class}). Response suppressed."
            )
        if mb.get("is_safe") is False:
            logger.warning(f"Response contains embedded injection: {mb['injection_type']}")
            raise PolicyViolationError(
                f"LLM response contains an injection ({mb['injection_type']}). Response suppressed."
            )

    # ── PolicyProvider protocol ────────────────────────────────────────────
    async def evaluate_input(self, state: dict[str, Any]) -> None:
        pass

    async def evaluate_output(self, response: Any) -> None:
        self.validate(response)

    async def evaluate_tool(self, tool_call: dict[str, Any]) -> None:
        pass