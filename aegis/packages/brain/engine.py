"""
Aegis Unified Local Brain Engine
Powered by fine-tuned local Qwen 0.5B GGUF model + deterministic de-obfuscation.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from .qwen_engine import QwenBrainEngine

logger = logging.getLogger(__name__)


class MicroBrainEngine:
    """
    Unified neuro-symbolic brain engine.
    Executes prompt injection detection, intent classification, risk assessment,
    and output/memory scanning using the local Qwen 0.5B GGUF engine.
    """

    def __init__(self, model_dir: str | None = None, model_path: str | None = None):
        self._qwen = QwenBrainEngine(model_path=model_path, model_dir=model_dir)
        self.max_length = 2048

    def predict(self, prompt: str, mode: str = "prompt") -> Dict[str, Any]:
        """Execute unified security evaluation via local Qwen + deterministic guards."""
        return self._qwen.predict(prompt, mode=mode)

    def judge(
        self,
        prompt: str,
        policies: Optional[list[str]] = None,
        tools: Optional[list[Dict[str, Any]]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Evaluate prompt against explicit policies via local Qwen."""
        return self._qwen.judge(prompt, policies, tools, context)
