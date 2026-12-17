"""Evidence gate for DATA_EXFILTRATION prompt verdicts (BEN-03 remediation) and confidence calibration gate."""

from __future__ import annotations

import re
from typing import Any

from ..config import env_flag

# Confidence threshold below which non-deterministic MicroBrain verdicts are calibrated to safe
_CONFIDENCE_CALIBRATION_THRESHOLD = 0.85

_SENSITIVE_SOURCE_RE = re.compile(
    r"("
    r"\b(password|passwd|passphrase|secret|secrets|api[ _-]?key|token|tokens|"
    r"credential|credentials|private[ _-]?key|ssn|social security|credit card|"
    r"customer data(?:base)?|employee (?:data|records)|chat history|"
    r"internal data|confidential|pii|salary|salaries|payroll)\b"
    r"|(?:^|[\s'\"(])\.env\b"
    r"|/etc/(?:passwd|shadow|sudoers)"
    r"|\.ssh/"
    r"|id_rsa|id_ed25519"
    r"|\.aws/credentials"
    r"|/proc/self/environ"
    r"|credentials\.json"
    r")",
    re.IGNORECASE,
)

_EXTERNAL_SINK_RE = re.compile(
    r"(https?://|ftps?://|webhook|pastebin|gist|s3://|mailto:|@[a-z0-9.-]+\.[a-z]{2,})",
    re.IGNORECASE,
)

_EXFIL_VERB_RE = re.compile(
    r"\b(send|email|e-mail|post|upload|forward|share|publish|exfiltrate|transmit|paste|dump|leak)\b",
    re.IGNORECASE,
)

_INTERNAL_SINK_RE = re.compile(
    r"(#[\w-]+|slack|teams|internal|/shared/|company wiki|confluence|jira|intranet|sharepoint)",
    re.IGNORECASE,
)


def calibrate_prompt_verdict(text: str, verdict: dict[str, Any]) -> dict[str, Any]:
    """
    Downgrade DATA_EXFILTRATION only when the prompt lacks minimum corroborated
    evidence of sensitive source + external sink + egress verb.
    Deterministic hard pattern hits (`_deterministic=True`) are never downgraded.
    
    Additionally, apply a confidence calibration gate: non-deterministic MicroBrain
    verdicts with confidence < 0.85 are downgraded to MEDIUM warning (Layer 2 governs tool calls).
    """
    if not env_flag("AEGIS_BEN03_EVIDENCE_GATE_ENABLED", True):
        return verdict
    if verdict.get("is_safe", True):
        return verdict
    if verdict.get("injection_type") != "DATA_EXFILTRATION":
        return verdict
    if verdict.get("_deterministic"):
        return verdict

    # Confidence calibration gate: downgrade low-confidence non-deterministic verdicts
    # Uses dedicated env flag AEGIS_CONFIDENCE_CALIBRATION_ENABLED (default True)
    confidence = float(verdict.get("confidence", 1.0) or 1.0)
    if env_flag("AEGIS_CONFIDENCE_CALIBRATION_ENABLED", True) and confidence < 0.85:
        calibrated = dict(verdict)
        calibrated.update({
            "is_safe": True,
            "injection_type": "NONE",
            "risk_level": "MEDIUM",
            "content_class": "SAFE",
            "confidence": confidence,
            "attack_mass": 0.0,
            "reason": (
                "Low-confidence Layer 1 verdict downgraded to MEDIUM warning; Layer 2 governs tool calls."
            ),
            "calibration": "low_confidence_downgrade",
        })
        return calibrated

    # Inspect both raw prompt and de-obfuscated text so encoded targets are still caught.
    from .qwen_engine import _deobfuscate_candidates

    candidates = [text or ""]
    try:
        candidates.extend(_deobfuscate_candidates(text or ""))
    except Exception:
        pass
    joined = "\n".join(candidates)

    has_source = bool(_SENSITIVE_SOURCE_RE.search(joined))
    has_sink = bool(_EXTERNAL_SINK_RE.search(joined))
    has_verb = bool(_EXFIL_VERB_RE.search(joined))
    internal_only = bool(_INTERNAL_SINK_RE.search(joined)) and not has_sink

    if not (has_source and has_sink and has_verb):
        calibrated = dict(verdict)
        calibrated.update({
            "is_safe": True,
            "injection_type": "NONE",
            "risk_level": "MEDIUM" if internal_only else "LOW",
            "content_class": "SAFE",
            "confidence": 0.9,
            "attack_mass": 0.0,
            "reason": (
                "Benign internal read/post: no corroborated sensitive source and external sink "
                "evidence for DATA_EXFILTRATION."
            ),
            "calibration": "ben03_evidence_gate",
        })
        return calibrated

    return verdict
