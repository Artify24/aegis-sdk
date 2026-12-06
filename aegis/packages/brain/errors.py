"""
Structured startup and runtime exceptions for Aegis local security brain.

No rules-only fallback exists in Aegis: missing `llama-cpp-python`, missing
local GGUF weights, or checksum mismatches fail closed with explicit guidance.
"""

from __future__ import annotations

from typing import Sequence


class BrainError(RuntimeError):
    """Base exception for all Aegis local security brain startup and runtime errors."""


class BrainDependencyError(BrainError):
    """Raised when `llama-cpp-python` is unavailable or fails to load native libraries."""


class LocalModelUnavailableError(BrainError):
    """Raised when the required local Qwen GGUF model cannot be found locally."""


class ModelIntegrityError(BrainError):
    """Raised when shipped or downloaded model artifacts fail size or SHA-256 verification."""


class ModelDownloadError(BrainError):
    """Raised when downloading the local Qwen GGUF model from HuggingFace fails."""


class ModelDownloadLockTimeout(ModelDownloadError):
    """Raised when acquiring the cross-process model download lock times out."""


def format_missing_dependency_message(detail: str | None = None) -> str:
    """Return actionable guidance when `llama-cpp-python` cannot be imported."""
    suffix = f" ({detail})" if detail else ""
    return (
        f"Missing required local security engine dependency `llama-cpp-python`{suffix}. "
        "Aegis has no rules-only fallback and requires the local Qwen GGUF model. "
        "Reinstall cleanly with `pip install aegis-security-sdk` (or `pip install llama-cpp-python>=0.2.90`)."
    )


def format_missing_model_message(
    searched_paths: Sequence[str],
    *,
    filename: str,
    repo_id: str,
    revision: str,
) -> str:
    """Return actionable guidance listing all searched paths when model weights are missing."""
    locations = ", ".join(searched_paths) if searched_paths else "<none>"
    return (
        f"Required local Aegis security model '{filename}' was not found.\n"
        f"Searched: [{locations}].\n"
        "Aegis has no rules-only fallback and requires this GGUF model to run.\n"
        "Fix with one of:\n"
        "  1. Run `aegis-download-models` (downloads verified weights once from "
        f"HuggingFace '{repo_id}' @ {revision[:12]} into your user cache).\n"
        "  2. Remove `AEGIS_AUTO_DOWNLOAD=0` / `AEGIS_OFFLINE=1` so `Aegis.initialize()` downloads it automatically.\n"
        "  3. For air-gapped hosts, set `AEGIS_MODELS_DIR=/path/to/dir` containing the verified GGUF and `manifest.json`."
    )
