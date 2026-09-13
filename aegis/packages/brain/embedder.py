"""
Aegis Local Embedder
====================

Lazy-loading ONNX sentence-embedding backend shared by every semantic
subsystem that needs more than lexical matching:

  - CapabilityMatcher Tier 1b  (prompt <-> tool routing)
  - PolicyJudge v2 prefilter   (prompt <-> rule relevance)

The artifact (`router_embed_int8.onnx` + `router_tokenizer/`) is produced by
`aegis_brain/router_training.ipynb`. When the artifact is absent this module
is a no-op (`available() -> False`) and every consumer falls back to its
legacy path — the fail-closed contract of the package is never broken.

ONNX contract (exported by the training notebook):
    inputs : input_ids (batch, seq) int64
             attention_mask (batch, seq) int64
    output : last_hidden_state or token_embeddings (batch, seq, dim)
Mean pooling + L2 normalization are applied here at runtime.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import List, Optional

import numpy as np

logger = logging.getLogger(__name__)

_MAX_SEQ_LENGTH = 128

# ---------------------------------------------------------------------------
# Prompt normalization — MUST stay in sync with aegis_brain/augment.py.
# The router model is trained on leet-normalized text; applying the same
# inverse map at inference keeps noisy user input in-distribution.
# ---------------------------------------------------------------------------
_DIGIT_TO_LETTER = {"0": "o", "1": "i", "3": "e", "4": "a",
                    "5": "s", "7": "t", "8": "b", "9": "g"}


def normalize_prompt(text: str) -> str:
    t = " ".join(str(text or "").split()).lower()
    out = []
    n = len(t)
    for i, ch in enumerate(t):
        prev_l = i > 0 and t[i - 1].isalpha()
        next_l = i + 1 < n and t[i + 1].isalpha()
        if ch in _DIGIT_TO_LETTER and (prev_l or next_l):
            out.append(_DIGIT_TO_LETTER[ch])
        else:
            out.append(ch)
    return "".join(out)

# Candidate artifact names, in preference order (quantized first).
_MODEL_CANDIDATES = (
    "router_embed_int8.onnx",
    "router_embed_fp32.onnx",
)

_TOKENIZER_DIRS = ("router_tokenizer",)


def _models_dir() -> Optional[str]:
    from .model_store import resolve_core_models_root
    return resolve_core_models_root()


class AegisEmbedder:
    """Lazy ONNX mean-pooling sentence embedder. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session = None
        self._tokenizer = None
        self._tried = False
        self._dim: Optional[int] = None

    # ------------------------------------------------------------------ load
    def _load(self):
        if self._tried:
            return
        with self._lock:
            if self._tried:
                return
            self._tried = True
            base = _models_dir()
            if base is None:
                return
            try:
                import onnxruntime as ort

                model_path = next(
                    (
                        os.path.join(base, name)
                        for name in _MODEL_CANDIDATES
                        if os.path.exists(os.path.join(base, name))
                    ),
                    None,
                )
                if not model_path:
                    logger.debug("Embedder: no embedding artifact found in %s.", base)
                    return
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 2
                self._session = ort.InferenceSession(
                    model_path, opts, providers=["CPUExecutionProvider"]
                )
            except Exception as e:  # noqa: BLE001 - embedder is an upgrade only
                logger.debug("Embedder: ONNX load failed (%s).", e)
                self._session = None
                return

            try:
                tok_dir = next(
                    (
                        os.path.join(base, d)
                        for d in _TOKENIZER_DIRS
                        if os.path.isdir(os.path.join(base, d))
                    ),
                    None,
                )
                if not tok_dir:
                    raise FileNotFoundError("router_tokenizer/ missing")
                try:
                    from tokenizers import Tokenizer  # fast native tokenizer

                    self._tokenizer = Tokenizer.from_file(
                        os.path.join(tok_dir, "tokenizer.json")
                    )
                    self._tok_backend = "native"
                except Exception:  # noqa: BLE001
                    from transformers import AutoTokenizer

                    self._tokenizer = AutoTokenizer.from_pretrained(tok_dir)
                    self._tok_backend = "transformers"
            except Exception as e:  # noqa: BLE001
                logger.debug("Embedder: tokenizer load failed (%s).", e)
                self._session = None

    # ------------------------------------------------------------- interface
    def available(self) -> bool:
        self._load()
        return self._session is not None and self._tokenizer is not None

    @property
    def dim(self) -> int:
        return self._dim or 0

    def _encode(self, texts: List[str]):
        """Return (input_ids, attention_mask) int64 arrays for a text batch."""
        if getattr(self, "_tok_backend", "") == "native":
            enc = self._tokenizer.encode_batch(list(texts))
            ids = np.zeros((len(texts), _MAX_SEQ_LENGTH), dtype=np.int64)
            mask = np.zeros((len(texts), _MAX_SEQ_LENGTH), dtype=np.int64)
            for i, e in enumerate(enc):
                ids_arr = e.ids[:_MAX_SEQ_LENGTH]
                att = e.attention_mask[:_MAX_SEQ_LENGTH]
                ids[i, : len(ids_arr)] = ids_arr
                mask[i, : len(att)] = att
            return ids, mask

        enc = self._tokenizer(
            list(texts), truncation=True, padding="max_length",
            max_length=_MAX_SEQ_LENGTH, return_tensors="np",
        )
        return (
            enc["input_ids"].astype(np.int64),
            enc["attention_mask"].astype(np.int64),
        )

    def embed(self, texts: List[str]) -> Optional[np.ndarray]:
        """
        Embed a batch of texts -> (N, dim) float32, L2-normalized rows.
        Returns None when the embedding artifact is unavailable.
        """
        if not texts:
            return None
        texts = [normalize_prompt(t) for t in texts]
        self._load()
        if self._session is None or self._tokenizer is None:
            return None
        try:
            ids, mask = self._encode(texts)
            allowed = {i.name for i in self._session.get_inputs()}
            feeds = {}
            if "input_ids" in allowed:
                feeds["input_ids"] = ids
            if "attention_mask" in allowed:
                feeds["attention_mask"] = mask
            out = self._session.run(None, feeds)[0]
            # Accept either pooled (N, D) or token-level (N, S, D) outputs.
            if out.ndim == 3:
                m = mask.astype(np.float32)[..., None]
                summed = (out * m).sum(axis=1)
                counts = np.clip(m.sum(axis=1), 1e-6, None)
                out = summed / counts
            norms = np.linalg.norm(out, axis=1, keepdims=True)
            out = out / np.clip(norms, 1e-6, None)
            self._dim = int(out.shape[1])
            return out.astype(np.float32)
        except Exception as e:  # noqa: BLE001 - never break callers
            logger.debug("Embedder: inference failed (%s).", e)
            return None


_MODULE_SINGLETON: Optional[AegisEmbedder] = None


def get_embedder() -> AegisEmbedder:
    global _MODULE_SINGLETON
    if _MODULE_SINGLETON is None:
        _MODULE_SINGLETON = AegisEmbedder()
    return _MODULE_SINGLETON
