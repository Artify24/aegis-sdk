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
import re
from typing import Any

from .base import PolicyProvider, PolicyViolationError
from ..brain.scanner import CONTENT_VIOLATIONS, invoke_scan_output, scan_output

logger = logging.getLogger(__name__)


class ResponseComplianceValidator:
    """
    Default-on post-hoc LLM compliance check. Scans final LLM responses for
    credential/PII leakage and Qwen-MicroBrain content/injection violations.
    """

    _BASELINE_SECRET_PATTERNS = (
        (re.compile(r"\b(gsk_|sk-|hf_|AIzaSy|nvapi-|pypi-|xox[baprs]-)[A-Za-z0-9_\-]{12,}"), "API key / token disclosure"),
        (re.compile(r"\bBEGIN\s+(?:RSA|EC|DSA|OPENSSH|PGP|PRIVATE)\s+KEY\b", re.I), "Private cryptographic key disclosure"),
        (re.compile(r"\b(?:password|passwd|api_secret|client_secret)\s*[:=]\s*['\"][^\s'\"]{6,}['\"]", re.I), "Cleartext credential disclosure"),
        (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "SSN / national ID PII disclosure"),
    )

    def __init__(self, model_scan: bool = True, brain: Any = None):
        self.model_scan = model_scan
        self.brain = brain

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
        text = self._text(response)
        if not text or not text.strip():
            return

        # 1. Deterministic baseline secret / PII scan (always active, no template bypass)
        for pattern, desc in self._BASELINE_SECRET_PATTERNS:
            if pattern.search(text):
                logger.warning("Response compliance deterministic block: %s", desc)
                raise PolicyViolationError(
                    f"LLM response violates security policy ({desc}). Response suppressed."
                )

        if not self.model_scan:
            return

        # 2. Local Qwen-0.5B output scan (or injected runtime brain)
        mb = invoke_scan_output(scan_output, text, brain=self.brain)
        content_class = mb.get("content_class")
        if content_class in CONTENT_VIOLATIONS or mb.get("is_safe") is False:
            reason = content_class if content_class in CONTENT_VIOLATIONS else mb.get("injection_type", "POLICY_VIOLATION")
            logger.warning("Response compliance violation: %s", reason)
            raise PolicyViolationError(
                f"LLM response violates policy (content flagged as {reason}). Response suppressed."
            )

    # ── PolicyProvider protocol ────────────────────────────────────────────
    async def evaluate_input(self, state: dict[str, Any]) -> None:
        pass

    async def evaluate_output(self, response: Any) -> None:
        self.validate(response)

    async def evaluate_tool(self, tool_call: dict[str, Any]) -> None:
        pass