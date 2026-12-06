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

    def __init__(
        self,
        model_dir: str | None = None,
        model_path: str | None = None,
        *,
        strict: bool = False,
        defer_load: bool = False,
        auto_download: Optional[bool] = None,
        n_ctx: int = 2048,
        n_threads: int = 4,
    ):
        self._qwen = QwenBrainEngine(
            model_path=model_path,
            model_dir=model_dir,
            n_ctx=n_ctx,
            n_threads=n_threads,
            strict=strict,
            defer_load=defer_load,
            auto_download=auto_download,
        )
        self.max_length = n_ctx

    @property
    def is_ready(self) -> bool:
        return self._qwen.llm is not None

    @property
    def model_path(self) -> Optional[str]:
        return self._qwen.model_path

    def ensure_ready(self, *, auto_download: Optional[bool] = None) -> "MicroBrainEngine":
        """Verify local runtime dependencies, ensure verified GGUF exists, and load it once."""
        self._qwen.ensure_ready(strict=True, auto_download=auto_download)
        return self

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
