"""
Aegis Information Flow Control (IFC)
Single-tag dynamic taint tracking across agent inputs, tool outputs, and execution memory.
"""

from enum import Enum
from typing import Any, Dict
import logging

logger = logging.getLogger(__name__)

class TaintLevel(str, Enum):
    SAFE = "SAFE"             # Trusted system constants, verified developer definitions
    UNTRUSTED = "UNTRUSTED"   # User prompts, external tool outputs, scraped data, emails

class IFCContext:
    """
    Tracks and propagates taint labels for data flows within an execution session.
    """
    def __init__(self):
        self._taints: Dict[str, TaintLevel] = {}

    def tag(self, key: str, level: TaintLevel = TaintLevel.UNTRUSTED) -> None:
        """Explicitly tag a variable or source."""
        self._taints[key] = level

    def get_taint(self, key: str, default: TaintLevel = TaintLevel.UNTRUSTED) -> TaintLevel:
        """Returns the taint level of a specific data item."""
        return self._taints.get(key, default)

    def propagate(self, source_keys: list[str], destination_key: str) -> TaintLevel:
        """
        Calculates monotonic taint join:
        If ANY input source is UNTRUSTED -> destination is UNTRUSTED.
        """
        for k in source_keys:
            if self.get_taint(k) == TaintLevel.UNTRUSTED:
                self._taints[destination_key] = TaintLevel.UNTRUSTED
                return TaintLevel.UNTRUSTED
        self._taints[destination_key] = TaintLevel.SAFE
        return TaintLevel.SAFE

    def is_safe_for_sink(self, source_key: str, sink_risk: str) -> bool:
        """
        Evaluates whether tainted data is permitted to flow into a high-risk tool or sink.
        """
        taint = self.get_taint(source_key)
        if taint == TaintLevel.UNTRUSTED and sink_risk in ("HIGH", "CRITICAL"):
            return False
        return True
