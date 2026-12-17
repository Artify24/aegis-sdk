"""
Prebuilt ``llama-server`` runtime manager for Aegis local MicroBrain.

Allows ``pip install aegis-security-sdk`` to remain 100% pure-Python (no
``llama-cpp-python`` C++ compilation required) while still running the local
HuggingFace GGUF model with full GBNF grammar constraints on Windows, macOS,
and Linux.

Resolution order for the ``llama-server`` binary:
  1. ``$AEGIS_LLAMA_SERVER_PATH`` (explicit path override / air-gapped hosts)
  2. ``llama-server`` found on ``PATH``
  3. Cached binary in ``~/.aegis/bin/<platform>/`` (or ``$AEGIS_BIN_DIR``)
  4. One-time atomic download of the official prebuilt ``ggml-org/llama.cpp``
     CPU release archive from GitHub Releases.
"""

from __future__ import annotations

import atexit
import logging
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
from typing import Any, Optional
import zipfile

import httpx

from .errors import BrainDependencyError, BrainError
from .model_store import _locked_download

logger = logging.getLogger(__name__)

# Fallback pinned release tag in case GitHub /releases/latest API is rate-limited.
_FALLBACK_LLAMA_TAG = "b5124"
_GITHUB_API_LATEST = "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest"
_GITHUB_API_TAG = "https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/{tag}"
_DEFAULT_DOWNLOAD_TIMEOUT = 120.0
_SERVER_START_TIMEOUT = 45.0


def _platform_tag() -> tuple[str, str]:
    """Return ``(platform_key, executable_name)`` for the host OS and CPU."""
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    is_arm = machine in {"arm64", "aarch64"}

    if sys_name == "windows":
        return ("win-cpu-x64", "llama-server.exe")
    if sys_name == "darwin":
        return ("macos-arm64" if is_arm else "macos-x64", "llama-server")
    if sys_name == "linux":
        return ("ubuntu-arm64" if is_arm else "ubuntu-x64", "llama-server")
    raise BrainDependencyError(
        f"Unsupported OS '{platform.system()}' for prebuilt llama-server auto-download."
    )


def _bin_cache_dir(platform_key: str) -> Path:
    override = os.getenv("AEGIS_BIN_DIR")
    base = Path(override).expanduser() if override else Path.home() / ".aegis" / "bin"
    return base / platform_key


def _find_binary_in_dir(directory: Path, exe_name: str) -> Optional[Path]:
    if not directory.exists():
        return None
    direct = directory / exe_name
    if direct.is_file():
        return direct
    for candidate in directory.rglob(exe_name):
        if candidate.is_file():
            return candidate
    return None


def _select_asset(assets: list[dict[str, Any]], platform_key: str) -> Optional[dict[str, Any]]:
    """Pick the best prebuilt CPU archive from a llama.cpp GitHub release."""
    patterns_by_platform = {
        "win-cpu-x64": ("bin-win-cpu-x64.zip", "bin-win-avx2-x64.zip"),
        "macos-arm64": ("bin-macos-arm64.tar.gz", "bin-macos-arm64.zip"),
        "macos-x64": ("bin-macos-x64.tar.gz", "bin-macos-x64.zip"),
        "ubuntu-x64": ("bin-ubuntu-x64.tar.gz", "bin-ubuntu-x64.zip"),
        "ubuntu-arm64": ("bin-ubuntu-arm64.tar.gz", "bin-ubuntu-arm64.zip"),
    }
    patterns = patterns_by_platform.get(platform_key, ())
    for pat in patterns:
        for asset in assets:
            name = str(asset.get("name", ""))
            if name.endswith(pat) and "cudart" not in name.lower():
                return asset
    return None


def _extract_archive(archive_path: Path, dest_dir: Path) -> None:
    if archive_path.suffix == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            zf.extractall(dest_dir)
    else:
        with tarfile.open(archive_path, "r:*") as tf:
            try:
                tf.extractall(dest_dir, filter="tar")
            except TypeError:
                tf.extractall(dest_dir)


def _auto_download_enabled(download: Optional[bool]) -> bool:
    if download is not None:
        return bool(download)
    raw = os.getenv("AEGIS_AUTO_DOWNLOAD", "").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return False
    return True


def _download_llama_server(platform_key: str, exe_name: str, cache_dir: Path) -> Path:
    """Atomically download and extract the prebuilt ``llama-server`` binary."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    lock_path = cache_dir / ".download.lock"

    with _locked_download(lock_path, timeout=300.0):
        existing = _find_binary_in_dir(cache_dir, exe_name)
        if existing is not None:
            return existing

        headers = {"Accept": "application/vnd.github+json", "User-Agent": "aegis-security-sdk"}
        with httpx.Client(follow_redirects=True, timeout=_DEFAULT_DOWNLOAD_TIMEOUT, headers=headers) as client:
            asset: Optional[dict[str, Any]] = None
            for url in (_GITHUB_API_LATEST, _GITHUB_API_TAG.format(tag=_FALLBACK_LLAMA_TAG)):
                try:
                    resp = client.get(url)
                    if resp.status_code != 200:
                        continue
                    candidate = _select_asset(resp.json().get("assets", []), platform_key)
                    if candidate is not None:
                        asset = candidate
                        break
                except Exception as exc:
                    logger.debug("Release metadata lookup failed for %s: %s", url, exc)

            if asset is None:
                raise BrainDependencyError(
                    f"No prebuilt llama-server binary found for platform '{platform_key}'. "
                    "Set AEGIS_LLAMA_SERVER_PATH=/path/to/llama-server."
                )

            download_url = str(asset["browser_download_url"])
            asset_name = str(asset["name"])
            logger.info("Downloading prebuilt llama-server (%s) for Aegis local MicroBrain...", asset_name)

            with tempfile.TemporaryDirectory(prefix="aegis_llama_dl_") as tmp:
                tmp_path = Path(tmp)
                archive_path = tmp_path / asset_name
                with client.stream("GET", download_url) as stream:
                    stream.raise_for_status()
                    with open(archive_path, "wb") as f:
                        for chunk in stream.iter_bytes(chunk_size=1024 * 256):
                            f.write(chunk)

                extract_dir = tmp_path / "extracted"
                extract_dir.mkdir(parents=True, exist_ok=True)
                _extract_archive(archive_path, extract_dir)

                # Flatten/move extracted contents into cache_dir
                for item in extract_dir.iterdir():
                    target = cache_dir / item.name
                    if target.exists():
                        if target.is_dir():
                            shutil.rmtree(target)
                        else:
                            target.unlink()
                    shutil.move(str(item), str(target))

        resolved = _find_binary_in_dir(cache_dir, exe_name)
        if resolved is None:
            raise BrainDependencyError(
                f"Downloaded archive '{asset_name}' did not contain '{exe_name}'."
            )
        if os.name != "nt":
            resolved.chmod(0o755)
            for lib in resolved.parent.glob("*.so*"):
                if lib.is_file() and not lib.is_symlink():
                    lib.chmod(0o755)
            for lib in resolved.parent.glob("*.dylib*"):
                if lib.is_file() and not lib.is_symlink():
                    lib.chmod(0o755)
        return resolved


def ensure_llama_server(*, download: Optional[bool] = None) -> str:
    """Resolve or download a usable ``llama-server`` executable path."""
    env_path = os.getenv("AEGIS_LLAMA_SERVER_PATH")
    if env_path:
        p = Path(env_path).expanduser()
        if p.is_file():
            return str(p)
        raise BrainDependencyError(f"AEGIS_LLAMA_SERVER_PATH '{env_path}' does not exist.")

    which_path = shutil.which("llama-server")
    if which_path:
        return which_path

    platform_key, exe_name = _platform_tag()
    cache_dir = _bin_cache_dir(platform_key)
    cached = _find_binary_in_dir(cache_dir, exe_name)
    if cached is not None:
        return str(cached)

    offline = os.getenv("AEGIS_OFFLINE", "").strip().lower() in {"1", "true", "yes"}
    if not _auto_download_enabled(download) or offline:
        raise BrainDependencyError(
            "Local MicroBrain requires `llama-server`. "
            "Enable auto-download (unset AEGIS_OFFLINE / AEGIS_AUTO_DOWNLOAD=0) or set AEGIS_LLAMA_SERVER_PATH."
        )

    return str(_download_llama_server(platform_key, exe_name, cache_dir))


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _build_server_env(server_bin: str, *, is_posix: Optional[bool] = None) -> dict[str, str]:
    """Build subprocess environment with shared-library paths for Linux/macOS."""
    proc_env = os.environ.copy()
    posix_mode = (os.name != "nt") if is_posix is None else is_posix
    if posix_mode:
        bin_dir = Path(server_bin).resolve().parent
        lib_dirs = [str(bin_dir), str(bin_dir.parent / "lib")]
        for var in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            existing = proc_env.get(var, "")
            proc_env[var] = os.pathsep.join([*lib_dirs, *([existing] if existing else [])])
    return proc_env


class LlamaServerClient:
    """Drop-in ``Llama``-compatible client backed by a local ``llama-server`` subprocess."""

    is_llama_server = True

    def __init__(
        self,
        *,
        server_bin: str,
        model_path: str,
        n_ctx: int = 2048,
        n_threads: int = 4,
        verbose: bool = False,
    ) -> None:
        self._server_bin = server_bin
        self._model_path = model_path
        self._port = _pick_free_port()
        self._base_url = f"http://127.0.0.1:{self._port}"
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._http = httpx.Client(base_url=self._base_url, timeout=60.0)

        cmd = [
            server_bin,
            "-m",
            model_path,
            "--host",
            "127.0.0.1",
            "--port",
            str(self._port),
            "-c",
            str(n_ctx),
            "-t",
            str(n_threads),
        ]
        if not verbose:
            cmd.append("--log-disable")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        stdout_target = None if verbose else subprocess.DEVNULL
        stderr_target = None if verbose else subprocess.PIPE

        proc_env = _build_server_env(server_bin)

        self._proc = subprocess.Popen(
            cmd,
            stdout=stdout_target,
            stderr=stderr_target,
            env=proc_env,
            creationflags=creationflags,
        )
        atexit.register(self.close)
        self._wait_ready()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + _SERVER_START_TIMEOUT
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                stderr_tail = ""
                if self._proc.stderr is not None:
                    try:
                        stderr_tail = self._proc.stderr.read().decode("utf-8", errors="replace")[-500:]
                    except Exception:
                        pass
                raise BrainError(
                    f"llama-server exited early (code {self._proc.returncode}): {stderr_tail}"
                )
            try:
                resp = self._http.get("/health")
                if resp.status_code == 200:
                    return
            except Exception:
                pass
            time.sleep(0.25)

        self.close()
        raise BrainError(f"Timed out waiting {_SERVER_START_TIMEOUT}s for llama-server to become ready.")

    def __call__(self, prompt: str, **kwargs: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "prompt": prompt,
            "n_predict": int(kwargs.get("max_tokens", 256)),
            "temperature": float(kwargs.get("temperature", 0.0)),
            "stop": kwargs.get("stop") or [],
            "stream": False,
        }
        grammar = kwargs.get("grammar")
        if isinstance(grammar, str) and grammar.strip():
            payload["grammar"] = grammar

        with self._lock:
            resp = self._http.post("/completion", json=payload)
            resp.raise_for_status()
            data = resp.json()

        content = data.get("content", "")
        return {"choices": [{"text": content}]}

    def close(self) -> None:
        proc = getattr(self, "_proc", None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._proc = None
        http = getattr(self, "_http", None)
        if http is not None:
            try:
                http.close()
            except Exception:
                pass
