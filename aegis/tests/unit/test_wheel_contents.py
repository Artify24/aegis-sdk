"""Unit tests for pure-Python packaging metadata, MANIFEST exclusions, and archive checks."""

import io
import re
import tarfile
import zipfile
from pathlib import Path

import pytest

from aegis import _version, publish

AEGIS_ROOT = Path(__file__).resolve().parents[2]


def _extract_toml_section(text: str, header: str) -> str:
    pattern = rf"^\[{re.escape(header)}\]\s*$([\s\S]*?)(?=^\[|\Z)"
    m = re.search(pattern, text, re.MULTILINE)
    assert m, f"Missing [{header}] section in pyproject.toml"
    return m.group(1)


def test_pyproject_pure_python_dependencies_and_extras():
    pyproject = (AEGIS_ROOT / "pyproject.toml").read_text(encoding="utf-8")

    project_sec = _extract_toml_section(pyproject, "project")
    assert re.search(r'^requires-python\s*=\s*">=3\.10,\s*<3\.15"', project_sec, re.MULTILINE)
    deps_match = re.search(r"dependencies\s*=\s*\[([\s\S]*?)\]", project_sec)
    assert deps_match
    base_deps = deps_match.group(1)
    for required_core_dep in (
        "httpx",
        "huggingface_hub",
        "filelock",
    ):
        assert required_core_dep in base_deps

    for forbidden_core_dep in (
        "llama-cpp-python",
        "aegis-brain-qwen",
        "python-dotenv",
        "langchain-groq",
        "crewai",
    ):
        assert forbidden_core_dep not in base_deps

    opt_sec = _extract_toml_section(pyproject, "project.optional-dependencies")
    assert "local = [" not in opt_sec
    assert "llama-cpp-python" not in opt_sec
    assert f'shards = ["aegis-brain-qwen=={_version.__version__}"]' in opt_sec
    assert "crewai" not in opt_sec

    all_match = re.search(r"all\s*=\s*\[([\s\S]*?)\]", opt_sec)
    assert all_match
    assert "llama-cpp-python" not in all_match.group(1)

    urls_sec = _extract_toml_section(pyproject, "project.urls")
    assert "https://github.com/Artify24/aegis-sdk" in urls_sec


def test_license_and_manifest_exclusions_present():
    assert (AEGIS_ROOT / "LICENSE").is_file()
    manifest_in = (AEGIS_ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    for pattern in ("*.gguf", "*.onnx", ".env*", "*creds*", "prune tests", "prune testing"):
        assert pattern in manifest_in


def test_check_archive_members_blocks_forbidden_files():
    valid = [
        "aegis/__init__.py",
        "aegis/_version.py",
        "aegis/packages/brain/models/manifest.json",
        "aegis/packages/brain/models/labels.json",
        f"aegis_security_sdk-{_version.__version__}.dist-info/licenses/LICENSE",
    ]
    publish._check_archive_members(valid, "valid-wheel")

    for bad_entry in (
        "aegis/packages/aegis.cp313-win_amd64.pyd",
        "aegis/packages/libfoo.so",
        "aegis/packages/brain/models/aegis-brain-qwen-0.5b-q4_k_m.gguf",
        "aegis/.env",
        "aegis/.env.production",
        "aegis/creds",
        "aegis/tests/unit/test_version.py",
        "aegis/testing/aegis_ui.py",
        "aegis/packages/aegis.pyc",
    ):
        with pytest.raises(RuntimeError, match="forbidden entries"):
            publish._check_archive_members([*valid, bad_entry], "bad-archive")


def test_verify_artifacts_validates_wheel_and_sdist(tmp_path, monkeypatch):
    ver = _version.__version__
    wheel_path = tmp_path / f"aegis_security_sdk-{ver}-py3-none-any.whl"
    sdist_path = tmp_path / f"aegis_security_sdk-{ver}.tar.gz"

    with zipfile.ZipFile(wheel_path, "w") as zf:
        zf.writestr("aegis/_version.py", f'__version__ = "{ver}"\n')
        zf.writestr("aegis/packages/brain/models/manifest.json", "{}")
        zf.writestr("aegis/packages/brain/models/labels.json", "{}")

    with tarfile.open(sdist_path, "w:gz") as tf:
        for rel in (
            "_version.py",
            "README.md",
            "LICENSE",
            "packages/brain/models/manifest.json",
            "packages/brain/models/labels.json",
        ):
            data = b"ok"
            info = tarfile.TarInfo(name=f"aegis-security-sdk-{ver}/{rel}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))

    monkeypatch.setattr(publish, "DIST_DIR", tmp_path)

    class _OkProc:
        returncode = 0

    monkeypatch.setattr(publish.subprocess, "run", lambda *a, **kw: _OkProc())
    verified = publish._verify_artifacts()
    assert verified == [wheel_path, sdist_path]

    # Inject a .env file into the sdist and ensure verification rejects it.
    with tarfile.open(sdist_path, "w:gz") as tf:
        data = b"GROQ_API_KEY=secret"
        info = tarfile.TarInfo(name=f"aegis-security-sdk-{ver}/.env")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

    with pytest.raises(RuntimeError, match="forbidden entries"):
        publish._verify_artifacts()
