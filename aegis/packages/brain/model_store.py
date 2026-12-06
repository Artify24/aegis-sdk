"""
Model Store — Unified artifact resolver, atomic HuggingFace downloader, & SHA-256 verifier.

Resolution order (first match wins, negative checks never cached):
  1. Explicit ``model_path`` / ``model_dir`` argument (when passed)
  2. ``$AEGIS_MODELS_DIR``            (user override / air-gapped deployments)
  3. ``packages/brain/models/``       (repo / editable checkout)
  4. User cache directory             (OS cache for one-time HF downloads)
  5. ``aegis_brain_qwen``             (optional ``[shards]`` air-gapped wheel)

Downloaded and cached GGUF weights are strictly verified by exact byte size and
streaming SHA-256 before loading.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import threading
import time
from typing import Any, Optional, Sequence
import uuid

from ..._version import __version__ as _AEGIS_VERSION
from .errors import (
    LocalModelUnavailableError,
    ModelDownloadError,
    ModelDownloadLockTimeout,
    ModelIntegrityError,
    format_missing_model_message,
)

logger = logging.getLogger(__name__)

MODELS_VERSION = os.getenv("AEGIS_MODELS_VERSION", _AEGIS_VERSION)

DEFAULT_HF_REPO_ID = "artify24/aegis-model"
DEFAULT_HF_REVISION = "55381115d5c6e1a93bdaf77756b33d1e54708c93"
_CORE_MARKER = "aegis-brain-qwen-0.5b-q4_k_m.gguf"
DEFAULT_MODEL_SIZE = 397807584
DEFAULT_MODEL_SHA256 = "253000dcfd25610054ef0f3bd159ede640af2c76dbb876ba1deed741f7c6571b"

_DISK_HEADROOM_BYTES = 200 * 1024 * 1024  # 200 MiB free headroom
_DEFAULT_LOCK_TIMEOUT = 900.0
_DEFAULT_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0, 4.0)

_UNSET = object()
_resolved_core_root: Optional[object | str] = _UNSET
_verified_roots: set[str] = set()
_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


@contextmanager
def _locked_download(lock_path: Path, timeout: float):
    """Serialize both threads and processes on *lock_path* with fail-closed timeout."""
    from filelock import FileLock, Timeout

    key = os.path.abspath(str(lock_path))
    with _LOCKS_GUARD:
        tlock = _PATH_LOCKS.setdefault(key, threading.Lock())

    wait_sec = -1.0 if timeout is None or timeout < 0 else float(timeout)
    acquired = tlock.acquire(timeout=wait_sec) if wait_sec >= 0 else tlock.acquire()
    if not acquired:
        raise ModelDownloadLockTimeout(
            f"Timed out after {timeout}s waiting for in-process model download lock at '{lock_path}'."
        )
    try:
        fl = FileLock(str(lock_path), timeout=timeout)
        try:
            with fl:
                yield
        except Timeout as exc:
            raise ModelDownloadLockTimeout(
                f"Timed out after {timeout}s waiting for model download lock at '{lock_path}'."
            ) from exc
    finally:
        tlock.release()


@dataclass(frozen=True)
class ModelSpec:
    """Pinned model artifact coordinates and integrity metadata."""

    repo_id: str
    revision: str
    filename: str
    size: int
    sha256: str
    companion_files: tuple[str, ...] = ("labels.json", "manifest.json")


DEFAULT_MODEL_SPEC = ModelSpec(
    repo_id=DEFAULT_HF_REPO_ID,
    revision=DEFAULT_HF_REVISION,
    filename=_CORE_MARKER,
    size=DEFAULT_MODEL_SIZE,
    sha256=DEFAULT_MODEL_SHA256,
)


def get_user_models_dir() -> Path:
    """Return the cross-platform per-user cache directory for Aegis model weights."""
    cache_override = os.environ.get("AEGIS_CACHE_DIR")
    if cache_override:
        return Path(cache_override) / "models"
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return base / "aegis" / "models"


def _auto_download_enabled(download: Optional[bool]) -> bool:
    """Return True if automatic HuggingFace download should run when model is missing."""
    if download is not None:
        return bool(download)
    offline = os.environ.get("AEGIS_OFFLINE", "").strip().lower()
    if offline in ("1", "true", "yes", "on"):
        return False
    flag = os.environ.get("AEGIS_AUTO_DOWNLOAD", "").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    return True


def resolve_core_models_root() -> Optional[str]:
    """Return the verified directory containing Qwen GGUF artifacts, or None (never caches misses)."""
    global _resolved_core_root
    if _resolved_core_root is not _UNSET and isinstance(_resolved_core_root, str):
        if _has_file(_resolved_core_root, _CORE_MARKER):
            verify_models_dir(_resolved_core_root)
            return _resolved_core_root
        _resolved_core_root = _UNSET

    for root in _iter_core_roots():
        if _has_file(root, _CORE_MARKER):
            verify_models_dir(root)
            _resolved_core_root = root
            logger.debug("model_store: verified Qwen models at %s", root)
            return root

    try:
        import aegis_brain_qwen  # type: ignore[import-not-found]

        qwen_path = aegis_brain_qwen.get_qwen_model_path()
        if qwen_path and os.path.isfile(qwen_path):
            pkg_root = str(Path(qwen_path).parent)
            _resolved_core_root = pkg_root
            logger.debug("model_store: assembled Qwen model via aegis_brain_qwen at %s", pkg_root)
            return pkg_root
    except Exception as exc:
        logger.debug("model_store: aegis_brain_qwen fallback unavailable: %s", exc)

    logger.debug(
        "model_store: Qwen model '%s' not found locally; run `aegis-download-models` or set $AEGIS_MODELS_DIR.",
        _CORE_MARKER,
    )
    return None


def resolve_artifact(rel_path: str) -> Optional[str]:
    """Return the absolute path for *rel_path* after verifying manifest integrity, or None."""
    for root in _iter_core_roots():
        candidate = os.path.join(root, rel_path)
        if os.path.exists(candidate):
            verify_models_dir(root, required_file=rel_path)
            return candidate
    return None


def resolve_artifact_dir(dirname: str) -> Optional[str]:
    """Resolve a directory artifact by name."""
    return resolve_artifact(dirname)


def _iter_core_roots(model_dir: Optional[str] = None) -> Sequence[str]:
    """Yield ordered, deduplicated candidate directories for Qwen model artifacts."""
    roots: list[str] = []

    def _add(p: Optional[str]) -> None:
        if p and p not in roots:
            roots.append(p)

    if model_dir:
        _add(os.path.abspath(model_dir))

    env = os.environ.get("AEGIS_MODELS_DIR")
    if env:
        _add(os.path.abspath(env))

    _add(os.path.join(os.path.dirname(os.path.abspath(__file__)), "models"))
    _add(str(get_user_models_dir()))
    _add(_find_package_dir("aegis_brain_qwen"))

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


def verify_model_file(
    filepath: str | Path,
    *,
    expected_size: Optional[int] = None,
    expected_sha256: Optional[str] = None,
    enforce_check: bool = False,
) -> None:
    """Verify exact byte size and streaming SHA-256 of a model file (fail-closed)."""
    if not enforce_check and os.environ.get("AEGIS_SKIP_MODEL_CHECK") == "1":
        return

    target = Path(filepath)
    if not target.is_file():
        raise ModelIntegrityError(f"Model artifact missing: {target}")

    actual_size = target.stat().st_size
    if expected_size is not None and actual_size != expected_size:
        raise ModelIntegrityError(
            f"Model size mismatch for {target.name}: expected {expected_size} bytes, got {actual_size} bytes."
        )

    if expected_sha256 is not None:
        actual_sha = _sha256(str(target))
        if actual_sha.lower() != expected_sha256.lower():
            raise ModelIntegrityError(
                f"Model checksum mismatch for {target.name}: "
                f"expected {expected_sha256}, got {actual_sha}."
            )


def verify_models_dir(model_root: str, required_file: Optional[str] = None) -> None:
    """
    Verify manifest.json checksums inside *model_root* (fail-closed).
    Raises ModelIntegrityError on corrupt manifest, missing listed artifact,
    or size/SHA-256 mismatch unless AEGIS_SKIP_MODEL_CHECK=1.
    """
    if os.environ.get("AEGIS_SKIP_MODEL_CHECK") == "1":
        return

    norm_root = os.path.abspath(model_root)
    if norm_root in _verified_roots and required_file is None:
        return

    manifest_path = os.path.join(norm_root, "manifest.json")
    if not os.path.isfile(manifest_path):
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
            continue
        fpath = os.path.join(norm_root, rel)
        if not os.path.isfile(fpath):
            missing.append(rel)
            continue
        expected_sha = info.get("sha256") if isinstance(info, dict) else None
        expected_size = info.get("size") if isinstance(info, dict) else None
        if not expected_sha:
            bad.append(f"{rel} (missing sha256)")
            continue
        if isinstance(expected_size, int) and Path(fpath).stat().st_size != expected_size:
            bad.append(f"{rel} (size mismatch)")
            continue
        actual_sha = _sha256(fpath)
        if actual_sha != expected_sha:
            bad.append(f"{rel} (checksum mismatch)")

    if required_file and required_file in missing:
        raise ModelIntegrityError(
            f"Required model artifact '{required_file}' missing from {norm_root}"
        )
    if bad or missing:
        raise ModelIntegrityError(
            f"Model integrity check failed in {norm_root}: mismatch/corrupt={bad}, missing={missing}"
        )

    _verified_roots.add(norm_root)


def _sha256(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_candidate_in_dir(
    root: str,
    candidate: str,
    spec: ModelSpec,
) -> None:
    """Verify a candidate model file using manifest.json and/or pinned ModelSpec."""
    manifest_file = os.path.join(root, "manifest.json")
    if os.path.isfile(manifest_file):
        verify_models_dir(root, required_file=spec.filename)
        # If no explicit custom manifest overrode the spec file, also verify size/hash if canonical.
        env_dir = os.environ.get("AEGIS_MODELS_DIR")
        is_custom_dir = bool(env_dir and os.path.abspath(env_dir) == os.path.abspath(root))
        if not is_custom_dir:
            verify_model_file(candidate, expected_size=spec.size, expected_sha256=spec.sha256)
    else:
        verify_model_file(candidate, expected_size=spec.size, expected_sha256=spec.sha256)


def resolve_verified_model_path(
    spec: Optional[ModelSpec] = None,
    *,
    explicit_path: Optional[str] = None,
    model_dir: Optional[str] = None,
) -> tuple[Optional[str], list[str]]:
    """
    Search ordered local directories for *spec.filename* and verify integrity.
    Returns ``(verified_path_or_None, searched_paths)``. Never caches misses.
    """
    if spec is None:
        spec = DEFAULT_MODEL_SPEC
    searched: list[str] = []

    if explicit_path is not None:
        exp = os.path.abspath(explicit_path)
        searched.append(exp)
        if not os.path.isfile(exp):
            raise LocalModelUnavailableError(
                format_missing_model_message(
                    searched,
                    filename=spec.filename,
                    repo_id=spec.repo_id,
                    revision=spec.revision,
                )
            )
        parent = os.path.dirname(exp)
        manifest_file = os.path.join(parent, "manifest.json")
        if os.path.isfile(manifest_file):
            verify_models_dir(parent, required_file=os.path.basename(exp))
        elif os.path.basename(exp) == spec.filename:
            verify_model_file(exp, expected_size=spec.size, expected_sha256=spec.sha256)
        return exp, searched

    for root in _iter_core_roots(model_dir=model_dir):
        candidate = os.path.join(root, spec.filename)
        searched.append(candidate)
        if os.path.isfile(candidate):
            _verify_candidate_in_dir(root, candidate, spec)
            return candidate, searched

    try:
        import aegis_brain_qwen  # type: ignore[import-not-found]

        qwen_path = aegis_brain_qwen.get_qwen_model_path()
        if qwen_path:
            searched.append(qwen_path)
            if os.path.isfile(qwen_path):
                verify_model_file(qwen_path, expected_size=spec.size, expected_sha256=spec.sha256)
                return qwen_path, searched
    except Exception as exc:
        logger.debug("model_store: aegis_brain_qwen fallback unavailable: %s", exc)

    return None, searched


def _check_free_disk_space(target_dir: Path, required_bytes: int) -> None:
    if os.environ.get("AEGIS_SKIP_DISK_CHECK") == "1":
        return
    usage = shutil.disk_usage(target_dir)
    if usage.free < required_bytes:
        raise ModelDownloadError(
            f"Insufficient disk space in '{target_dir}': need at least {required_bytes} bytes "
            f"(model + headroom), but only {usage.free} bytes are available."
        )


def _fsync_file(path: Path) -> None:
    try:
        with open(path, "rb") as f:
            os.fsync(f.fileno())
    except OSError:
        pass


def _is_non_retryable_download_error(exc: Exception) -> bool:
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int) and 400 <= status < 500 and status not in (408, 429):
        return True
    name = type(exc).__name__
    if name in ("RepositoryNotFoundError", "RevisionNotFoundError", "EntryNotFoundError"):
        return True
    return isinstance(exc, ModelIntegrityError)


def _hf_fetch_with_retries(
    spec: ModelSpec,
    filename: str,
    staging_dir: Path,
    retry_delays: Sequence[float],
) -> Path:
    from huggingface_hub import hf_hub_download

    hf_cache = staging_dir / ".hf_cache"
    last_exc: Optional[Exception] = None
    max_attempts = 1 + len(retry_delays)

    for attempt in range(max_attempts):
        try:
            downloaded = hf_hub_download(
                repo_id=spec.repo_id,
                filename=filename,
                revision=spec.revision,
                local_dir=str(staging_dir),
                cache_dir=str(hf_cache),
                force_download=True,
            )
            return Path(downloaded)
        except Exception as exc:
            if _is_non_retryable_download_error(exc):
                raise ModelDownloadError(
                    f"HuggingFace rejected request for '{spec.repo_id}' ({filename} @ {spec.revision}): {exc}"
                ) from exc
            last_exc = exc
            if attempt < len(retry_delays):
                delay = retry_delays[attempt]
                logger.warning(
                    "Transient HuggingFace download error for %s (attempt %d/%d): %s; retrying in %.1fs",
                    filename,
                    attempt + 1,
                    max_attempts,
                    exc,
                    delay,
                )
                time.sleep(delay)

    raise ModelDownloadError(
        f"Failed to download '{filename}' from HuggingFace '{spec.repo_id}' "
        f"after {max_attempts} attempts: {last_exc}"
    ) from last_exc


def download_model(
    *,
    spec: Optional[ModelSpec] = None,
    target_dir: Optional[str | Path] = None,
    force: bool = False,
    lock_timeout: float = _DEFAULT_LOCK_TIMEOUT,
    retry_delays: Sequence[float] = _DEFAULT_RETRY_DELAYS,
) -> str:
    """
    Atomically download and verify pinned Qwen GGUF weights from HuggingFace.

    Protected by both an in-process thread lock and cross-process ``filelock.FileLock``.
    Writes into a private staging directory, verifies byte size + SHA-256 strictly,
    fsyncs, and performs atomic ``os.replace``. Interrupted downloads leave no dirty cache.
    """
    if spec is None:
        spec = DEFAULT_MODEL_SPEC
    if target_dir is not None:
        dest_dir = Path(target_dir).resolve()
    elif os.environ.get("AEGIS_MODELS_DIR"):
        dest_dir = Path(os.environ["AEGIS_MODELS_DIR"]).resolve()
    else:
        dest_dir = get_user_models_dir().resolve()

    dest_dir.mkdir(parents=True, exist_ok=True)
    lock_path = dest_dir / f".{spec.filename}.lock"
    final_model = dest_dir / spec.filename

    with _locked_download(lock_path, lock_timeout):
        if not force and final_model.is_file():
            verify_model_file(
                final_model,
                expected_size=spec.size,
                expected_sha256=spec.sha256,
                enforce_check=True,
            )
            return str(final_model)

        _check_free_disk_space(dest_dir, spec.size + _DISK_HEADROOM_BYTES)

        staging_dir = dest_dir / f".tmp-{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex[:8]}"
        staging_dir.mkdir(parents=True, exist_ok=True)
        try:
            staged_model = _hf_fetch_with_retries(spec, spec.filename, staging_dir, retry_delays)
            # Always strictly verify checksum & size for downloaded HF weights (never skip).
            verify_model_file(
                staged_model,
                expected_size=spec.size,
                expected_sha256=spec.sha256,
                enforce_check=True,
            )

            staged_companions: list[tuple[str, Path]] = []
            for comp in spec.companion_files:
                try:
                    comp_path = _hf_fetch_with_retries(spec, comp, staging_dir, retry_delays)
                    if comp_path.is_file():
                        _fsync_file(comp_path)
                        staged_companions.append((comp, comp_path))
                except ModelDownloadError as exc:
                    logger.debug("Optional companion artifact '%s' unavailable: %s", comp, exc)

            _fsync_file(staged_model)
            os.replace(str(staged_model), str(final_model))
            for comp_name, comp_src in staged_companions:
                os.replace(str(comp_src), str(dest_dir / comp_name))

            verify_model_file(
                final_model,
                expected_size=spec.size,
                expected_sha256=spec.sha256,
                enforce_check=True,
            )
            global _resolved_core_root
            _resolved_core_root = str(dest_dir)
            _verified_roots.discard(os.path.abspath(str(dest_dir)))
            logger.info("Verified Aegis Qwen GGUF model stored at %s", final_model)
            return str(final_model)
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)


def ensure_model(
    *,
    download: Optional[bool] = None,
    force: bool = False,
    explicit_path: Optional[str] = None,
    model_dir: Optional[str] = None,
    spec: Optional[ModelSpec] = None,
    lock_timeout: float = _DEFAULT_LOCK_TIMEOUT,
) -> str:
    """
    Resolve and verify the local Qwen GGUF model, downloading from HuggingFace if
    missing and auto-download is enabled. Never caches misses.
    """
    if spec is None:
        spec = DEFAULT_MODEL_SPEC
    if force:
        if explicit_path is not None:
            raise LocalModelUnavailableError(
                f"Cannot use force=True together with explicit model_path='{explicit_path}'."
            )
        return download_model(spec=spec, target_dir=model_dir, force=True, lock_timeout=lock_timeout)

    found, searched = resolve_verified_model_path(
        spec=spec,
        explicit_path=explicit_path,
        model_dir=model_dir,
    )
    if found is not None:
        return found

    if not _auto_download_enabled(download):
        raise LocalModelUnavailableError(
            format_missing_model_message(
                searched,
                filename=spec.filename,
                repo_id=spec.repo_id,
                revision=spec.revision,
            )
        )

    return download_model(spec=spec, target_dir=model_dir, force=False, lock_timeout=lock_timeout)


def generate_manifest(model_dir: str, version: str) -> dict[str, Any]:
    """Walk *model_dir*, hash every artifact (excluding manifest.json itself), and return manifest dict."""
    manifest: dict[str, Any] = {"version": version, "files": {}}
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


def cli_download(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint (`aegis-download-models`) to inspect, download, and verify local weights."""
    parser = argparse.ArgumentParser(
        prog="aegis-download-models",
        description="Verify or pre-download Aegis local Qwen GGUF security model weights.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify local model weights only without downloading (exits non-zero if missing/invalid).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download and re-verify model weights into the cache or --dir directory.",
    )
    parser.add_argument(
        "--dir",
        dest="target_dir",
        default=None,
        help="Target directory for downloaded model weights (default: user cache or $AEGIS_MODELS_DIR).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON status.",
    )
    args = parser.parse_args(argv)

    payload: dict[str, Any] = {
        "repo_id": DEFAULT_MODEL_SPEC.repo_id,
        "revision": DEFAULT_MODEL_SPEC.revision,
        "filename": DEFAULT_MODEL_SPEC.filename,
        "size": DEFAULT_MODEL_SPEC.size,
        "sha256": DEFAULT_MODEL_SPEC.sha256,
        "cache_dir": str(get_user_models_dir()),
    }

    try:
        if args.check:
            found, searched = resolve_verified_model_path(model_dir=args.target_dir)
            if not found:
                raise LocalModelUnavailableError(
                    format_missing_model_message(
                        searched,
                        filename=DEFAULT_MODEL_SPEC.filename,
                        repo_id=DEFAULT_MODEL_SPEC.repo_id,
                        revision=DEFAULT_MODEL_SPEC.revision,
                    )
                )
            path = found
            payload["status"] = "verified"
        else:
            path = ensure_model(
                download=True,
                force=args.force,
                model_dir=args.target_dir,
            )
            payload["status"] = "downloaded" if args.force else "ready"
        payload["path"] = path
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"Aegis model {payload['status']}: {path}")
        return 0
    except Exception as exc:
        payload["status"] = "error"
        payload["error"] = str(exc)
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1
