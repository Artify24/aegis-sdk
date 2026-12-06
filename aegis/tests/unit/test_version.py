"""Unit tests ensuring one single version source across SDK, manifest, and models."""

import importlib
import json
import re
from pathlib import Path

import aegis
from aegis import Aegis, _version
from aegis.packages.brain import model_store
from aegis.packages.context import SDK_VERSION, ExecutionContext
from aegis.packages.observability.models import AuditInfo, ReportContext, SDKInfo

AEGIS_ROOT = Path(__file__).resolve().parents[2]


def test_version_matches_private_module():
    assert aegis.__version__ == _version.__version__
    assert isinstance(aegis.__version__, str) and len(aegis.__version__) > 0


def test_pyproject_uses_dynamic_single_version_source():
    pyproject = (AEGIS_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^dynamic\s*=\s*\[\s*"version"\s*\]', pyproject, re.MULTILINE)
    assert 'version = {attr = "aegis._version.__version__"}' in pyproject


def test_manifest_and_runtime_defaults_match_package_version(monkeypatch):
    expected = aegis.__version__

    manifest_path = AEGIS_ROOT / "packages" / "brain" / "models" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["version"] == expected

    monkeypatch.delenv("AEGIS_MODELS_VERSION", raising=False)
    importlib.reload(model_store)
    assert model_store.MODELS_VERSION == expected

    agent = Aegis()
    assert agent.version == expected
    assert SDK_VERSION == expected
    assert ExecutionContext(request=None).sdk_version == expected
    assert ReportContext().sdk_version == expected
    assert SDKInfo().version == expected
    assert AuditInfo().sdk_version == expected


def test_publish_script_reads_same_version():
    from aegis import publish

    assert publish.VERSION == aegis.__version__
