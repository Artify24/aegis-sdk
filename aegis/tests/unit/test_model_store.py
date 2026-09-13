"""Unit tests for the model_store artifact resolver."""
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _reset_cache():
    """Reset the module-level resolution cache between tests."""
    import aegis.packages.brain.model_store as ms
    ms._resolved_core_root = ms._UNSET
    ms._resolved_policy_nli = ms._UNSET
    ms._verified_roots.clear()
    yield
    ms._resolved_core_root = ms._UNSET
    ms._resolved_policy_nli = ms._UNSET
    ms._verified_roots.clear()


@pytest.fixture()
def fake_models(tmp_path):
    """Create a fake models directory with the core marker file."""
    models = tmp_path / "models"
    models.mkdir()
    (models / "microbrain_int8.onnx").write_bytes(b"fake-onnx-bytes")
    (models / "labels.json").write_text("{}")
    (models / "calibration.json").write_text("{}")
    tok = models / "microbrain_tokenizer"
    tok.mkdir()
    (tok / "tokenizer.json").write_text("{}")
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
    def test_finds_file_in_core_root(self, fake_models, monkeypatch):
        monkeypatch.setenv("AEGIS_MODELS_DIR", str(fake_models))
        from aegis.packages.brain.model_store import resolve_artifact
        assert resolve_artifact("microbrain_int8.onnx") is not None

    def test_finds_file_in_policy_root(self, monkeypatch, tmp_path):
        policy_dir = tmp_path / "policy"
        policy_dir.mkdir()
        (policy_dir / "policy_nli_int8.onnx").write_bytes(b"fake")
        monkeypatch.delenv("AEGIS_MODELS_DIR", raising=False)
        from aegis.packages.brain import model_store as ms
        monkeypatch.setattr(ms, "_iter_all_roots", lambda: [str(policy_dir)])
        assert ms.resolve_artifact("policy_nli_int8.onnx") == str(policy_dir / "policy_nli_int8.onnx")

    def test_returns_none_when_missing(self, monkeypatch, tmp_path):
        monkeypatch.delenv("AEGIS_MODELS_DIR", raising=False)
        from aegis.packages.brain import model_store as ms
        monkeypatch.setattr(ms, "_iter_all_roots", lambda: [str(tmp_path / "empty")])
        assert ms.resolve_artifact("nope.onnx") is None


class TestManifest:
    def test_generate_and_write(self, fake_models):
        from aegis.packages.brain.model_store import generate_manifest, write_manifest
        manifest = generate_manifest(str(fake_models), "1.0.1")
        assert manifest["version"] == "1.0.1"
        assert "microbrain_int8.onnx" in manifest["files"]
        assert "sha256" in manifest["files"]["microbrain_int8.onnx"]
        assert manifest["files"]["microbrain_int8.onnx"]["size"] > 0

        dest = write_manifest(str(fake_models), "1.0.1")
        assert os.path.isfile(dest)
        loaded = json.loads(Path(dest).read_text())
        assert loaded["version"] == "1.0.1"

    def test_checksum_mismatch_detected(self, fake_models, caplog):
        import logging
        from aegis.packages.brain import model_store as ms

        manifest_path = fake_models / "manifest.json"
        manifest = {
            "version": "1.0.1",
            "files": {
                "microbrain_int8.onnx": {
                    "size": 999,
                    "sha256": "0000000000000000000000000000000000000000000000000000000000000000",
                }
            },
        }
        manifest_path.write_text(json.dumps(manifest))

        with caplog.at_level(logging.WARNING, logger="aegis.packages.brain.model_store"):
            ms._verify_if_present(str(fake_models))

        assert any("checksum mismatch" in record.message for record in caplog.records)
