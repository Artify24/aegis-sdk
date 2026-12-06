"""
Shared Aegis Brain scanning helpers for runtime call sites:
  1. ResponseComplianceValidator  (policy/evaluate_output)  -> mode="output"
  2. MemoryWriteGate              (memory write path)        -> mode="output"
  3. MemoryValidationStage        (history read scan)        -> mode="output"
  4. ResultNormalizer             (tool outputs)             -> mode="output"
"""

from __future__ import annotations

import threading

from .engine import MicroBrainEngine
from .schema import CONTENT_VIOLATIONS

_ENGINE_LOCK = threading.Lock()
_ENGINE: MicroBrainEngine | None = None


def set_shared_engine(engine: MicroBrainEngine) -> None:
    """Share an already-verified MicroBrainEngine instance across runtime scanners."""
    global _ENGINE
    with _ENGINE_LOCK:
        _ENGINE = engine


def _get_engine() -> MicroBrainEngine:
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            _ENGINE = MicroBrainEngine(strict=True)
        return _ENGINE


def scan_text(text: str) -> dict:
    """Run security scan on user-prompt text (`mode='prompt'`)."""
    return _get_engine().predict(text, mode="prompt")


def scan_output(text: str) -> dict:
    """
    Scan assistant responses, tool outputs, and memory text using the
    output-specialized prompt (`mode='output'`).
    """
    return _get_engine().predict(text, mode="output")


def scan_memory(text: str) -> dict:
    """Scan memory entries using output/memory mode."""
    return _get_engine().predict(text, mode="output")


def is_injection(text: str) -> bool:
    """True when the Brain engine blocks the text as unsafe."""
    return scan_text(text)["is_safe"] is False


def is_content_violation(text: str) -> bool:
    """True when the content-compliance classification flags out-of-policy content."""
    return scan_output(text).get("content_class") in CONTENT_VIOLATIONS
