"""Unit tests for the Qwen-0.5B model_store artifact resolver & fail-closed SHA-256 verification."""
import json
import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _reset_cache():
    """Reset module-level resolution cache between tests."""
    import aegis.packages.brain.model_store as ms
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


class TestResolveCoreModelsRoot:
    def test_env_var_wins(self, fake_models, monkeypatch):
        monkeypatch.setenv("AEGIS_MODELS_DIR", str(fake_models))
        from aegis.packages.brain.model_store import resolve_core_models_root
        assert resolve_core_models_root() == str(fake_models)

    def test_dev_dir_found(self, fake_models, monkeypatch):
        monkeypatch.delenv("AEGIS_MODELS_DIR", raising=False)
        from aegis.packages.brain import model_store as ms
        monkeypatch.setattr(ms, "_iter_core_roots", lambda: [str(fake_models)])
        assert ms.resolve_core_models_root() == str(fake_models)

    def test_returns_none_when_nothing_found(self, monkeypatch, tmp_path):
        monkeypatch.delenv("AEGIS_MODELS_DIR", raising=False)
        from aegis.packages.brain import model_store as ms
        monkeypatch.setattr(ms, "_iter_core_roots", lambda: [str(tmp_path / "nope")])
        assert ms.resolve_core_models_root() is None


class TestResolveArtifact:
    def test_finds_gguf_in_core_root(self, fake_models, monkeypatch):
        monkeypatch.setenv("AEGIS_MODELS_DIR", str(fake_models))
        from aegis.packages.brain.model_store import resolve_artifact
        assert resolve_artifact("aegis-brain-qwen-0.5b-q4_k_m.gguf") == str(
            fake_models / "aegis-brain-qwen-0.5b-q4_k_m.gguf"
        )

    def test_returns_none_when_missing(self, monkeypatch, tmp_path):
        monkeypatch.delenv("AEGIS_MODELS_DIR", raising=False)
        from aegis.packages.brain import model_store as ms
        monkeypatch.setattr(ms, "_iter_core_roots", lambda: [str(tmp_path / "empty")])
        assert ms.resolve_artifact("nope.gguf") is None


class TestManifestIntegrity:
    def test_generate_write_and_verify(self, fake_models):
        from aegis.packages.brain.model_store import (
            generate_manifest,
            verify_models_dir,
            write_manifest,
        )

        manifest = generate_manifest(str(fake_models), "2.0.0")
        assert manifest["version"] == "2.0.0"
        assert "aegis-brain-qwen-0.5b-q4_k_m.gguf" in manifest["files"]
        assert "manifest.json" not in manifest["files"]
        assert "sha256" in manifest["files"]["aegis-brain-qwen-0.5b-q4_k_m.gguf"]
        assert manifest["files"]["aegis-brain-qwen-0.5b-q4_k_m.gguf"]["size"] > 0

        dest = write_manifest(str(fake_models), "2.0.0")
        assert os.path.isfile(dest)
        loaded = json.loads(Path(dest).read_text())
        assert loaded["version"] == "2.0.0"

        # Clean verification passes without raising ModelIntegrityError
        verify_models_dir(str(fake_models))

    def test_checksum_mismatch_raises_fail_closed(self, fake_models, monkeypatch):
        monkeypatch.delenv("AEGIS_SKIP_MODEL_CHECK", raising=False)
        from aegis.packages.brain.model_store import ModelIntegrityError, verify_models_dir

        manifest_path = fake_models / "manifest.json"
        manifest = {
            "version": "2.0.0",
            "files": {
                "aegis-brain-qwen-0.5b-q4_k_m.gguf": {
                    "size": 999,
                    "sha256": "0" * 64,
                }
            },
        }
        manifest_path.write_text(json.dumps(manifest))

        with pytest.raises(ModelIntegrityError, match="mismatch"):
            verify_models_dir(str(fake_models))
