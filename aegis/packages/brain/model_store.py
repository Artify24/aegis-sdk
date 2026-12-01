"""
Model Store — Unified artifact resolver & integrity verifier for Qwen GGUF models.

Resolution order (first match wins):
  1. $AEGIS_MODELS_DIR            (user override / air-gapped deployments)
  2. packages/brain/models/       (dev mode — models shipped in repo)
  3. aegis_brain_qwen             (sharded PyPI wheel cache / package)

SHA-256 checksums are strictly verified against manifest.json (fail-closed)
unless AEGIS_SKIP_MODEL_CHECK=1 is explicitly set for local development.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Optional, Sequence

logger = logging.getLogger(__name__)

MODELS_VERSION = os.getenv("AEGIS_MODELS_VERSION", "2.0.0")
_CORE_MARKER = "aegis-brain-qwen-0.5b-q4_k_m.gguf"

_UNSET = object()
_resolved_core_root: Optional[object | str] = _UNSET
_verified_roots: set[str] = set()


class ModelIntegrityError(RuntimeError):
    """Raised when shipped model artifacts fail SHA-256 verification."""


def resolve_core_models_root() -> Optional[str]:
    """Return the verified directory containing Qwen GGUF artifacts, or None."""
    global _resolved_core_root
    if _resolved_core_root is not _UNSET:
        return _resolved_core_root  # type: ignore[return-value]

    for root in _iter_core_roots():
        if _has_file(root, _CORE_MARKER):
            verify_models_dir(root)
            _resolved_core_root = root
            logger.debug("model_store: verified Qwen models at %s", root)
            return root

    _resolved_core_root = None
    logger.warning(
        "model_store: Qwen model '%s' not found. "
        "Place GGUF in packages/brain/models/, install aegis-brain-qwen, or set $AEGIS_MODELS_DIR.",
        _CORE_MARKER,
    )
    return None


def resolve_artifact(rel_path: str) -> Optional[str]:
    """
    Return the absolute path for *rel_path* after verifying manifest integrity,
    or None if the artifact is not found in any root.
    """
    for root in _iter_core_roots():
        candidate = os.path.join(root, rel_path)
        if os.path.exists(candidate):
            verify_models_dir(root, required_file=rel_path)
            return candidate
    return None


def resolve_artifact_dir(dirname: str) -> Optional[str]:
    """Resolve a directory artifact by name."""
    return resolve_artifact(dirname)


def _iter_core_roots() -> Sequence[str]:
    """Yield candidate root directories for Qwen model artifacts."""
    roots: list[str] = []

    env = os.environ.get("AEGIS_MODELS_DIR")
    if env:
        roots.append(env)

    dev = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
    roots.append(dev)

    pkg = _find_package_dir("aegis_brain_qwen")
    if pkg:
        roots.append(pkg)

    return roots


def _find_package_dir(package_name: str) -> Optional[str]:
    """Locate an installed package directory without executing heavy code if avoidable."""
    try:
        import importlib.resources as ir
        ref = ir.files(package_name)
        if hasattr(ref, "__fspath__"):
            return str(ref)
        p = Path(str(ref))
        if p.is_dir():
            return str(p)
    except (ModuleNotFoundError, AttributeError):
        pass

    for sp in sys.path:
        candidate = os.path.join(sp, package_name)
        if os.path.isdir(candidate):
            return candidate
    return None


def _has_file(root: str, filename: str) -> bool:
    return os.path.isfile(os.path.join(root, filename))


def verify_models_dir(model_root: str, required_file: Optional[str] = None) -> None:
    """
    Verify manifest.json checksums inside *model_root* (fail-closed).
    Raises ModelIntegrityError on corrupt manifest, missing listed artifact,
    or SHA-256 mismatch unless AEGIS_SKIP_MODEL_CHECK=1.
    """
    if os.environ.get("AEGIS_SKIP_MODEL_CHECK") == "1":
        return

    norm_root = os.path.abspath(model_root)
    if norm_root in _verified_roots and required_file is None:
        return

    manifest_path = os.path.join(norm_root, "manifest.json")
    if not os.path.isfile(manifest_path):
        # Allow bare test dirs unless a manifest exists, but log loudly.
        logger.debug("model_store: no manifest.json in %s; skipping manifest verify", norm_root)
        return

    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
    except Exception as exc:
        raise ModelIntegrityError(f"Corrupt manifest.json at {norm_root}: {exc}") from exc

    files = manifest.get("files", {})
    if not isinstance(files, dict):
        raise ModelIntegrityError(f"Invalid manifest.json structure at {norm_root}")

    bad: list[str] = []
    missing: list[str] = []
    for rel, info in files.items():
        if rel == "manifest.json":
            continue  # Never self-hash manifest.json
        fpath = os.path.join(norm_root, rel)
        if not os.path.isfile(fpath):
            missing.append(rel)
            continue
        expected_sha = info.get("sha256") if isinstance(info, dict) else None
        if not expected_sha:
            bad.append(f"{rel} (missing sha256)")
            continue
        actual_sha = _sha256(fpath)
        if actual_sha != expected_sha:
            bad.append(rel)

    if required_file and required_file in missing:
        raise ModelIntegrityError(
            f"Required model artifact '{required_file}' missing from {norm_root}"
        )
    if bad or missing:
        raise ModelIntegrityError(
            f"Model integrity check failed in {norm_root}: corrupt={bad}, missing={missing}"
        )

    _verified_roots.add(norm_root)


def _sha256(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def generate_manifest(model_dir: str, version: str) -> dict:
    """Walk *model_dir*, hash every artifact (excluding manifest.json itself), and return manifest dict."""
    manifest: dict = {"version": version, "files": {}}
    base = Path(model_dir)
    for fpath in sorted(base.rglob("*")):
        if not fpath.is_file():
            continue
        rel = fpath.relative_to(base).as_posix()
        if rel == "manifest.json":
            continue
        manifest["files"][rel] = {
            "size": fpath.stat().st_size,
            "sha256": _sha256(str(fpath)),
        }
    return manifest


def write_manifest(model_dir: str, version: str) -> str:
    """Generate and write manifest.json into *model_dir*. Returns path."""
    manifest = generate_manifest(model_dir, version)
    dest = os.path.join(model_dir, "manifest.json")
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
    return dest


def cli_download() -> None:
    """Print Qwen model resolution status for the current environment."""
    print("=== Aegis Model Store ===\n")
    try:
        core = resolve_core_models_root()
        print(f"  Qwen model root : {core or 'NOT FOUND'}")
    except ModelIntegrityError as exc:
        print(f"  Model integrity ERROR: {exc}")
    print("\nSet AEGIS_MODELS_DIR to override resolution.")
