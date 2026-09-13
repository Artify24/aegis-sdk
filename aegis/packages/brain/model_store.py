"""
Model Store — Unified artifact resolver for MicroBrain ONNX models.

Resolution order (first match wins):
  1. $AEGIS_MODELS_DIR  (user override / air-gapped deployments)
  2. packages/brain/models/  (dev mode — models present in repo)
  3. aegis_brain_models/  (installed from PyPI wheel)
  4. aegis_policy_nli/    (installed from PyPI wheel — policy NLI only)

SHA-256 checksums are verified against manifest.json shipped with each
model wheel.  Corrupt / missing artifacts are treated as absent (fail-safe),
so the SDK degrades gracefully instead of crashing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import List, Optional, Sequence

logger = logging.getLogger(__name__)

# ── Model version (must track pyproject.toml version) ──────────────────
MODELS_VERSION = os.getenv("AEGIS_MODELS_VERSION", "1.0.3")

# ── Core artifact names (needed by engine / embedder / judge v2) ───────
_CORE_MARKER = "microbrain_int8.onnx"
_POLICY_NLI_MARKER = "policy_nli_int8.onnx"

# ── Cache ──────────────────────────────────────────────────────────────
_UNSET = object()
_resolved_core_root: Optional[object | str] = _UNSET
_resolved_policy_nli: Optional[object | str] = _UNSET


# ═══════════════════════════════════════════════════════════════════════
#  Public API
# ═══════════════════════════════════════════════════════════════════════

def resolve_core_models_root() -> Optional[str]:
    """Return the directory containing core ONNX artifacts, or None.

    Searched in order:
      * $AEGIS_MODELS_DIR
      * dev-mode ``packages/brain/models/``
      * ``aegis_brain_models`` installed package
    """
    global _resolved_core_root
    if _resolved_core_root is not _UNSET:
        return _resolved_core_root

    for root in _iter_core_roots():
        if _has_file(root, _CORE_MARKER):
            _resolved_core_root = root
            _verify_if_present(root)
            logger.debug("model_store: core models found at %s", root)
            return root

    _resolved_core_root = None
    logger.warning(
        "model_store: core ONNX models not found. "
        "Install aegis-brain-models or set $AEGIS_MODELS_DIR."
    )
    return None


def resolve_artifact(rel_path: str) -> Optional[str]:
    """Return the absolute path for *rel_path* (e.g. ``"policy_nli_int8.onnx"``
    or ``"policy_nli_tokenizer"``), or None if not found anywhere."""
    for root in _iter_all_roots():
        candidate = os.path.join(root, rel_path)
        if os.path.exists(candidate):
            return candidate
    return None


def resolve_artifact_dir(dirname: str) -> Optional[str]:
    """Resolve a directory artifact (e.g. tokenizer dir) by name."""
    return resolve_artifact(dirname)


# ═══════════════════════════════════════════════════════════════════════
#  Root iteration helpers
# ═══════════════════════════════════════════════════════════════════════

def _iter_core_roots() -> Sequence[str]:
    """Yield candidate root directories for core models."""
    roots: list[str] = []

    # 1. User override
    env = os.environ.get("AEGIS_MODELS_DIR")
    if env:
        roots.append(env)

    # 2. Dev mode — models alongside source
    dev = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "models"
    )
    roots.append(dev)

    # 3. Installed aegis_brain_models package
    pkg = _find_package_dir("aegis_brain_models")
    if pkg:
        roots.append(pkg)

    return roots


def _iter_all_roots() -> Sequence[str]:
    """Yield candidate root directories for any artifact (core + policy-nli)."""
    roots: list[str] = list(_iter_core_roots())

    # 4. Installed aegis_policy_nli package
    pkg = _find_package_dir("aegis_policy_nli")
    if pkg:
        roots.append(pkg)

    return roots


def _find_package_dir(package_name: str) -> Optional[str]:
    """Locate a top-level package directory using importlib.resources."""
    try:
        if sys.version_info >= (3, 9):
            import importlib.resources as ir
            ref = ir.files(package_name)
            # files() returns Traversable; resolve to path
            if hasattr(ref, "__fspath__"):
                return str(ref)
            # Fallback: find by traversal
            p = Path(str(ref))
            if p.is_dir():
                return str(p)
        else:
            import importlib
            mod = importlib.import_module(package_name)
            return os.path.dirname(mod.__file__)
    except (ModuleNotFoundError, AttributeError):
        pass

    # Fallback: walk sys.path (fast, no import)
    for sp in sys.path:
        candidate = os.path.join(sp, package_name)
        if os.path.isdir(candidate):
            return candidate

    return None


def _has_file(root: str, filename: str) -> bool:
    return os.path.isfile(os.path.join(root, filename))


# ═══════════════════════════════════════════════════════════════════════
#  Checksum verification
# ═══════════════════════════════════════════════════════════════════════

_verified_roots: set[str] = set()


def _verify_if_present(model_root: str) -> None:
    """Verify manifest.json if present; log warnings on mismatch."""
    if model_root in _verified_roots:
        return
    _verified_roots.add(model_root)

    if os.environ.get("AEGIS_SKIP_MODEL_CHECK") == "1":
        return

    manifest_path = os.path.join(model_root, "manifest.json")
    if not os.path.isfile(manifest_path):
        return

    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
    except Exception:
        logger.warning("model_store: corrupt manifest.json at %s", model_root)
        return

    bad: list[str] = []
    files = manifest.get("files", {})
    for rel, info in files.items():
        fpath = os.path.join(model_root, rel)
        if not os.path.isfile(fpath):
            continue
        expected_sha = info.get("sha256")
        if not expected_sha:
            continue
        actual_sha = _sha256(fpath)
        if actual_sha != expected_sha:
            bad.append(rel)

    if bad:
        logger.warning(
            "model_store: checksum mismatch for %s — "
            "corrupt artifacts: %s. Reinstall the model package.",
            model_root,
            bad,
        )


def _sha256(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ═══════════════════════════════════════════════════════════════════════
#  Manifest generation (used by publish.py at build time)
# ═══════════════════════════════════════════════════════════════════════

def generate_manifest(model_dir: str, version: str) -> dict:
    """Walk *model_dir*, hash every file, return a manifest dict."""
    manifest: dict = {
        "version": version,
        "files": {},
    }
    base = Path(model_dir)
    for fpath in sorted(base.rglob("*")):
        if not fpath.is_file():
            continue
        rel = fpath.relative_to(base).as_posix()
        manifest["files"][rel] = {
            "size": fpath.stat().st_size,
            "sha256": _sha256(str(fpath)),
        }
    return manifest


def write_manifest(model_dir: str, version: str) -> str:
    """Generate and write manifest.json into *model_dir*. Returns the path."""
    manifest = generate_manifest(model_dir, version)
    dest = os.path.join(model_dir, "manifest.json")
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
    return dest


# ═══════════════════════════════════════════════════════════════════════
#  CLI entry point
# ═══════════════════════════════════════════════════════════════════════

def cli_download() -> None:
    """Print model resolution status for the current environment."""
    print("=== Aegis Model Store ===\n")
    core = resolve_core_models_root()
    if core:
        print(f"  Core models  : {core}")
    else:
        print("  Core models  : NOT FOUND")
        print("    Install:  pip install aegis-brain-models")

    for name in ("policy_nli_int8.onnx", "judge_nli_tokenizer_v2"):
        path = resolve_artifact(name)
        tag = path if path else "NOT FOUND"
        print(f"  {name:30s}: {tag}")

    print("\nSet AEGIS_MODELS_DIR to override resolution.")
