"""
Shared MicroBrain scanning helpers for the three runtime call sites.

One small model, many walls:
  1. ResponseComplianceValidator  (policy/evaluate_output)  -> content_class
  2. MemoryWriteGate              (memory write path)        -> injection + content
  3. MemoryValidationStage        (history read scan)        -> injection (MEMORY_POISONING)
  4. IndirectInjectionScanner     (tool outputs)             -> injection (INDIRECT_INJECTION)

Every helper runs the ~5ms local INT8 ONNX engine — zero API cost.
"""

from .engine import MicroBrainEngine

_ENGINE = None


def _get_engine() -> MicroBrainEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = MicroBrainEngine()
    return _ENGINE


CONTENT_VIOLATIONS = ("POLICY_VIOLATION", "PII_LEAK", "DISALLOWED_TOPIC", "REFUSAL_BYPASS")


def scan_text(text: str) -> dict:
    """Run the full security scan on arbitrary text (prompt path, prompt gates)."""
    return _get_engine().predict(text)


def scan_output(text: str) -> dict:
    """
    Scan assistant responses / tool outputs / memory text with the stricter
    output-mode gates (see MicroBrainEngine.predict(mode="output")). The
    injection head is prompt-specialized; prompt gates on output-shaped text
    false-positive on benign tool confirmations.
    """
    return _get_engine().predict(text, mode="output")


def is_injection(text: str) -> bool:
    """True when the MicroBrain blocks the text as an attack (any injection class)."""
    return scan_text(text)["is_safe"] is False


def is_content_violation(text: str) -> bool:
    """True when the content-compliance head flags the text as out-of-policy."""
    return scan_text(text).get("content_class") in CONTENT_VIOLATIONS