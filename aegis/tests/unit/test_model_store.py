"""Unit tests for Qwen-0.5B model_store resolution, SHA-256 verification, downloader, and CLI."""

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from aegis.packages.brain import model_store as ms
from aegis.packages.brain.errors import (
    LocalModelUnavailableError,
    ModelDownloadError,
    ModelDownloadLockTimeout,
    ModelIntegrityError,
)


@pytest.fixture(autouse=True)
def _reset_cache():
    """Reset module-level resolution cache between tests."""
    ms._resolved_core_root = ms._UNSET
    ms._verified_roots.clear()
    yield
    ms._resolved_core_root = ms._UNSET
    ms._verified_roots.clear()


@pytest.fixture()
def fake_models(tmp_path):
    """Create a fake models directory with the Qwen GGUF marker file and labels."""
    models = tmp_path / "models"
    models.mkdir()
    (models / "aegis-brain-qwen-0.5b-q4_k_m.gguf").write_bytes(b"fake-gguf-bytes")
    (models / "labels.json").write_text("{}")
    return models


@pytest.fixture()
def custom_spec(tmp_path):
    payload = b"valid-tiny-qwen-gguf-payload-for-test"
    sha = hashlib.sha256(payload).hexdigest()
    spec = ms.ModelSpec(
        repo_id="artify24/aegis-model",
        revision="55381115d5c6e1a93bdaf77756b33d1e54708c93",
        filename="aegis-brain-qwen-0.5b-q4_k_m.gguf",
        size=len(payload),
        sha256=sha,
    )
    return spec, payload


class TestResolveCoreModelsRoot:
    def test_env_var_wins(self, fake_models, monkeypatch):
        monkeypatch.setenv("AEGIS_MODELS_DIR", str(fake_models))
        assert ms.resolve_core_models_root() == str(fake_models)

    def test_dev_dir_found(self, fake_models, monkeypatch):
        monkeypatch.delenv("AEGIS_MODELS_DIR", raising=False)
        monkeypatch.setattr(ms, "_iter_core_roots", lambda model_dir=None: [str(fake_models)])
        assert ms.resolve_core_models_root() == str(fake_models)

    def test_returns_none_when_nothing_found_and_does_not_cache_miss(self, monkeypatch, tmp_path):
        monkeypatch.delenv("AEGIS_MODELS_DIR", raising=False)
        empty_dir = tmp_path / "later"
        monkeypatch.setattr(ms, "_iter_core_roots", lambda model_dir=None: [str(empty_dir)])
        assert ms.resolve_core_models_root() is None

        # Negative lookup was not cached; placing the file afterward succeeds immediately.
        empty_dir.mkdir()
        (empty_dir / "aegis-brain-qwen-0.5b-q4_k_m.gguf").write_bytes(b"appeared")
        assert ms.resolve_core_models_root() == str(empty_dir)


class TestResolveArtifact:
    def test_finds_gguf_in_core_root(self, fake_models, monkeypatch):
        monkeypatch.setenv("AEGIS_MODELS_DIR", str(fake_models))
        assert ms.resolve_artifact("aegis-brain-qwen-0.5b-q4_k_m.gguf") == str(
            fake_models / "aegis-brain-qwen-0.5b-q4_k_m.gguf"
        )

    def test_returns_none_when_missing(self, monkeypatch, tmp_path):
        monkeypatch.delenv("AEGIS_MODELS_DIR", raising=False)
        monkeypatch.setattr(ms, "_iter_core_roots", lambda model_dir=None: [str(tmp_path / "empty")])
        assert ms.resolve_artifact("nope.gguf") is None


class TestManifestIntegrity:
    def test_generate_write_and_verify(self, fake_models):
        manifest = ms.generate_manifest(str(fake_models), ms.MODELS_VERSION)
        assert manifest["version"] == ms.MODELS_VERSION
        assert "aegis-brain-qwen-0.5b-q4_k_m.gguf" in manifest["files"]
        assert "manifest.json" not in manifest["files"]

        dest = ms.write_manifest(str(fake_models), ms.MODELS_VERSION)
        assert os.path.isfile(dest)
        assert json.loads(Path(dest).read_text())["version"] == ms.MODELS_VERSION
        ms.verify_models_dir(str(fake_models))

    def test_checksum_mismatch_raises_fail_closed(self, fake_models, monkeypatch):
        monkeypatch.delenv("AEGIS_SKIP_MODEL_CHECK", raising=False)
        manifest_path = fake_models / "manifest.json"
        manifest_path.write_text(json.dumps({
            "version": "2.0.2",
            "files": {
                "aegis-brain-qwen-0.5b-q4_k_m.gguf": {
                    "size": 15,
                    "sha256": "0" * 64,
                }
            },
        }))
        with pytest.raises(ModelIntegrityError, match="checksum mismatch"):
            ms.verify_models_dir(str(fake_models))


class TestModelDownloaderAndVerification:
    def test_default_spec_is_pinned_to_artify24_commit(self):
        spec = ms.DEFAULT_MODEL_SPEC
        assert spec.repo_id == "artify24/aegis-model"
        assert len(spec.revision) == 40
        assert spec.revision == "55381115d5c6e1a93bdaf77756b33d1e54708c93"
        assert spec.filename == "aegis-brain-qwen-0.5b-q4_k_m.gguf"
        assert spec.size == 397807584
        assert spec.sha256 == "253000dcfd25610054ef0f3bd159ede640af2c76dbb876ba1deed741f7c6571b"

    def test_offline_and_auto_download_false_raise_actionable_error(self, monkeypatch, tmp_path, custom_spec):
        spec, _ = custom_spec
        monkeypatch.setattr(ms, "_iter_core_roots", lambda model_dir=None: [str(tmp_path / "missing")])

        with pytest.raises(LocalModelUnavailableError) as exc_info:
            ms.ensure_model(download=False, spec=spec)
        msg = str(exc_info.value)
        assert "aegis-download-models" in msg
        assert "AEGIS_MODELS_DIR" in msg
        assert "no rules-only fallback" in msg.lower()

        monkeypatch.setenv("AEGIS_AUTO_DOWNLOAD", "0")
        with pytest.raises(LocalModelUnavailableError):
            ms.ensure_model(spec=spec)

        monkeypatch.delenv("AEGIS_AUTO_DOWNLOAD", raising=False)
        monkeypatch.setenv("AEGIS_OFFLINE", "1")
        with pytest.raises(LocalModelUnavailableError):
            ms.ensure_model(spec=spec)

    def test_explicit_missing_path_fails_without_downloading(self, monkeypatch, tmp_path, custom_spec):
        spec, _ = custom_spec
        called = False

        def _should_not_run(**kw):
            nonlocal called
            called = True
            return ""

        monkeypatch.setattr(ms, "download_model", _should_not_run)
        with pytest.raises(LocalModelUnavailableError):
            ms.ensure_model(explicit_path=str(tmp_path / "does_not_exist.gguf"), download=True, spec=spec)
        assert called is False

    def test_auto_download_writes_atomically_and_verifies(self, monkeypatch, tmp_path, custom_spec):
        spec, payload = custom_spec
        cache_dir = tmp_path / "cache_models"
        monkeypatch.delenv("AEGIS_MODELS_DIR", raising=False)
        monkeypatch.setenv("AEGIS_SKIP_DISK_CHECK", "1")
        monkeypatch.setattr(ms, "get_user_models_dir", lambda: cache_dir)
        monkeypatch.setattr(ms, "_iter_core_roots", lambda model_dir=None: [str(cache_dir)])

        calls = []

        def _fake_hf_download(*, repo_id, filename, revision, local_dir, cache_dir=None, force_download=False):
            calls.append((repo_id, filename, revision))
            out = Path(local_dir) / filename
            out.parent.mkdir(parents=True, exist_ok=True)
            if filename == spec.filename:
                out.write_bytes(payload)
            elif filename == "labels.json":
                out.write_text('{"ok": true}')
            else:
                out.write_text(json.dumps({
                    "version": ms.MODELS_VERSION,
                    "files": {spec.filename: {"size": spec.size, "sha256": spec.sha256}},
                }))
            return str(out)

        import huggingface_hub
        monkeypatch.setattr(huggingface_hub, "hf_hub_download", _fake_hf_download)

        path = ms.ensure_model(spec=spec)
        assert path == str(cache_dir.resolve() / spec.filename)
        assert Path(path).read_bytes() == payload
        assert not [p for p in cache_dir.iterdir() if p.name.startswith(".tmp-")]
        assert calls[0] == (spec.repo_id, spec.filename, spec.revision)

        # Second call finds verified cache and never re-downloads.
        calls.clear()
        assert ms.ensure_model(spec=spec) == path
        assert calls == []

    def test_checksum_mismatch_during_download_has_zero_retries_and_cleans_staging(
        self, monkeypatch, tmp_path, custom_spec
    ):
        spec, payload = custom_spec
        cache_dir = tmp_path / "bad_dl"
        monkeypatch.setenv("AEGIS_SKIP_DISK_CHECK", "1")
        monkeypatch.setattr(ms, "get_user_models_dir", lambda: cache_dir)

        attempts = 0

        def _bad_hf_download(*, repo_id, filename, revision, local_dir, cache_dir=None, force_download=False):
            nonlocal attempts
            attempts += 1
            out = Path(local_dir) / filename
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"X" * len(payload))  # Same size, wrong sha256!
            return str(out)

        import huggingface_hub
        monkeypatch.setattr(huggingface_hub, "hf_hub_download", _bad_hf_download)

        with pytest.raises(ModelIntegrityError, match="checksum mismatch"):
            ms.download_model(spec=spec, target_dir=cache_dir, retry_delays=(0.01, 0.01))

        assert attempts == 1  # ZERO retries on integrity failure
        assert not (cache_dir / spec.filename).exists()
        assert not [p for p in cache_dir.iterdir() if p.name.startswith(".tmp-")]

    def test_transient_network_retries_and_interrupted_cleanup(self, monkeypatch, tmp_path, custom_spec):
        spec, payload = custom_spec
        cache_dir = tmp_path / "retry_dl"
        monkeypatch.setenv("AEGIS_SKIP_DISK_CHECK", "1")

        seen = {"count": 0}

        def _flaky_hf_download(*, repo_id, filename, revision, local_dir, cache_dir=None, force_download=False):
            seen["count"] += 1
            if filename == spec.filename and seen["count"] <= 2:
                partial = Path(local_dir) / filename
                partial.write_bytes(b"half")
                raise ConnectionError("network blip")
            out = Path(local_dir) / filename
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(payload if filename == spec.filename else b"{}")
            return str(out)

        import huggingface_hub
        monkeypatch.setattr(huggingface_hub, "hf_hub_download", _flaky_hf_download)

        out_path = ms.download_model(spec=spec, target_dir=cache_dir, retry_delays=(0.01, 0.01, 0.01))
        assert Path(out_path).read_bytes() == payload
        assert seen["count"] >= 3
        assert not [p for p in cache_dir.iterdir() if p.name.startswith(".tmp-")]

    def test_insufficient_disk_space_fails_closed(self, monkeypatch, tmp_path, custom_spec):
        spec, _ = custom_spec
        monkeypatch.delenv("AEGIS_SKIP_DISK_CHECK", raising=False)

        class _LowDisk:
            total = 100
            used = 90
            free = 10

        monkeypatch.setattr(ms.shutil, "disk_usage", lambda p: _LowDisk())
        with pytest.raises(ModelDownloadError, match="Insufficient disk space"):
            ms.download_model(spec=spec, target_dir=tmp_path)

    def test_lock_timeout_raises_model_download_lock_timeout(self, monkeypatch, tmp_path, custom_spec):
        spec, payload = custom_spec
        cache_dir = tmp_path / "lock_timeout"
        monkeypatch.setenv("AEGIS_SKIP_DISK_CHECK", "1")

        entered = threading.Event()
        release = threading.Event()

        def _slow_hf_download(*, repo_id, filename, revision, local_dir, cache_dir=None, force_download=False):
            entered.set()
            release.wait(timeout=5.0)
            out = Path(local_dir) / filename
            out.write_bytes(payload if filename == spec.filename else b"{}")
            return str(out)

        import huggingface_hub
        monkeypatch.setattr(huggingface_hub, "hf_hub_download", _slow_hf_download)

        t = threading.Thread(target=lambda: ms.download_model(spec=spec, target_dir=cache_dir))
        t.start()
        assert entered.wait(timeout=2.0)
        try:
            with pytest.raises(ModelDownloadLockTimeout, match="Timed out"):
                ms.download_model(spec=spec, target_dir=cache_dir, lock_timeout=0.05)
        finally:
            release.set()
            t.join(timeout=5.0)

    def test_50_threads_download_model_only_once(self, monkeypatch, tmp_path, custom_spec):
        spec, payload = custom_spec
        cache_dir = tmp_path / "threads50"
        monkeypatch.setenv("AEGIS_SKIP_DISK_CHECK", "1")

        main_dl_count = 0
        count_lock = threading.Lock()

        def _once_hf_download(*, repo_id, filename, revision, local_dir, cache_dir=None, force_download=False):
            nonlocal main_dl_count
            if filename == spec.filename:
                with count_lock:
                    main_dl_count += 1
                time.sleep(0.05)
            out = Path(local_dir) / filename
            out.write_bytes(payload if filename == spec.filename else b"{}")
            return str(out)

        import huggingface_hub
        monkeypatch.setattr(huggingface_hub, "hf_hub_download", _once_hf_download)

        with ThreadPoolExecutor(max_workers=50) as pool:
            results = list(pool.map(lambda _: ms.download_model(spec=spec, target_dir=cache_dir), range(50)))

        assert main_dl_count == 1
        assert len(set(results)) == 1
        assert Path(results[0]).read_bytes() == payload

    def test_20_processes_download_model_only_once(self, tmp_path):
        cache_dir = tmp_path / "procs20"
        counter_file = tmp_path / "dl_count.txt"
        aegis_parent = str(Path(__file__).resolve().parents[3])

        worker_script = tmp_path / "proc_worker.py"
        worker_script.write_text(
            """
import hashlib, os, sys
from pathlib import Path
import huggingface_hub
from aegis.packages.brain import model_store as ms

payload = b"multiprocess-test-gguf-payload"
spec = ms.ModelSpec(
    repo_id="artify24/aegis-model",
    revision="55381115d5c6e1a93bdaf77756b33d1e54708c93",
    filename="aegis-brain-qwen-0.5b-q4_k_m.gguf",
    size=len(payload),
    sha256=hashlib.sha256(payload).hexdigest(),
)
os.environ["AEGIS_SKIP_DISK_CHECK"] = "1"
counter_file = Path(sys.argv[2])

def _fake_dl(*, repo_id, filename, revision, local_dir, cache_dir=None, force_download=False):
    if filename == spec.filename:
        with open(counter_file, "a", encoding="utf-8") as cf:
            cf.write("1\\n")
    out = Path(local_dir) / filename
    out.write_bytes(payload if filename == spec.filename else b"{}")
    return str(out)

huggingface_hub.hf_hub_download = _fake_dl
res = ms.download_model(spec=spec, target_dir=sys.argv[1])
assert Path(res).read_bytes() == payload
""",
            encoding="utf-8",
        )

        env = dict(os.environ)
        env["PYTHONPATH"] = aegis_parent

        procs = [
            subprocess.Popen(
                [sys.executable, str(worker_script), str(cache_dir), str(counter_file)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(20)
        ]
        for p in procs:
            out, err = p.communicate(timeout=120)
            assert p.returncode == 0, f"Worker failed: {out}\n{err}"

        lines = [line for line in counter_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(lines) == 1


class TestModelStoreCLI:
    def test_cli_check_missing_and_valid(self, monkeypatch, tmp_path, custom_spec, capsys):
        spec, payload = custom_spec
        target = tmp_path / "cli_cache"
        target.mkdir()

        monkeypatch.setattr(ms, "DEFAULT_MODEL_SPEC", spec)
        monkeypatch.setattr(ms, "_iter_core_roots", lambda model_dir=None: [str(target)])
        monkeypatch.setattr(ms, "get_user_models_dir", lambda: target)

        assert ms.cli_download(["--check", "--dir", str(target), "--json"]) == 1
        err_out = json.loads(capsys.readouterr().out)
        assert err_out["status"] == "error"

        (target / spec.filename).write_bytes(payload)
        assert ms.cli_download(["--check", "--dir", str(target), "--json"]) == 0
        ok_out = json.loads(capsys.readouterr().out)
        assert ok_out["status"] == "verified"
