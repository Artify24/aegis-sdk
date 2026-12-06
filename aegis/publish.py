"""
Aegis SDK — Pure-Python PyPI Publisher
======================================
Builds the cross-platform pure-Python wheel (`py3-none-any.whl`) and source
distribution (`.tar.gz`) using standard `python -m build` and validates them
with `twine check`.

Primary release path is GitHub Actions Trusted Publishing (`.github/workflows/publish.yml`).
Local upload requires explicit `TWINE_USERNAME`/`TWINE_PASSWORD` or `.pypirc`.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
DIST_DIR = ROOT_DIR / "dist"
BUILD_DIR = ROOT_DIR / "build"


def _read_version() -> str:
    text = (ROOT_DIR / "_version.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
    if not m:
        raise RuntimeError(f"Unable to parse __version__ from {ROOT_DIR / '_version.py'}")
    return m.group(1)


VERSION = _read_version()


def clean() -> None:
    """Remove only local SDK build artifacts inside `aegis/`."""
    print("Step 1: Cleaning SDK build artifacts...")
    for target in (DIST_DIR, BUILD_DIR):
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            print(f"   Removed: {target.name}/")
    for egg in ROOT_DIR.glob("*.egg-info"):
        shutil.rmtree(egg, ignore_errors=True)
        print(f"   Removed: {egg.name}/")
    for p in ROOT_DIR.rglob("__pycache__"):
        if ".venv" not in p.parts:
            shutil.rmtree(p, ignore_errors=True)
    print("Clean done.\n")


_FORBIDDEN_SUFFIXES = (".pyd", ".so", ".dll", ".dylib", ".gguf", ".onnx", ".pyc", ".pyo")


def _check_archive_members(names: list[str], label: str) -> None:
    bad: list[str] = []
    for name in names:
        norm = name.replace("\\", "/")
        parts = norm.split("/")
        base = parts[-1]
        if (
            norm.endswith(_FORBIDDEN_SUFFIXES)
            or base == ".env"
            or base.startswith(".env.")
            or base == "creds"
            or "tests" in parts
            or "testing" in parts
            or "build_obf" in parts
            or "aegis_audit" in parts
        ):
            bad.append(name)
    if bad:
        raise RuntimeError(f"{label} contains forbidden entries: {bad}")


def _verify_artifacts() -> list[Path]:
    wheels = sorted(DIST_DIR.glob("*.whl"))
    sdists = sorted(DIST_DIR.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise RuntimeError(f"Expected 1 wheel and 1 sdist in {DIST_DIR}, got wheels={wheels}, sdists={sdists}")

    wheel = wheels[0]
    sdist = sdists[0]
    expected_wheel = f"aegis_security_sdk-{VERSION}-py3-none-any.whl"
    expected_sdist = f"aegis_security_sdk-{VERSION}.tar.gz"
    if wheel.name != expected_wheel:
        raise RuntimeError(f"Unexpected wheel filename: {wheel.name} (expected {expected_wheel})")
    if sdist.name != expected_sdist:
        raise RuntimeError(f"Unexpected sdist filename: {sdist.name} (expected {expected_sdist})")

    with zipfile.ZipFile(wheel) as zf:
        wheel_names = zf.namelist()
    _check_archive_members(wheel_names, f"Wheel ({wheel.name})")
    for req in ("aegis/_version.py", "aegis/packages/brain/models/manifest.json", "aegis/packages/brain/models/labels.json"):
        if req not in wheel_names:
            raise RuntimeError(f"Wheel missing required file: {req}")

    with tarfile.open(sdist, "r:gz") as tf:
        sdist_names = [m.name for m in tf.getmembers()]
    _check_archive_members(sdist_names, f"Sdist ({sdist.name})")
    for suffix in ("_version.py", "README.md", "LICENSE", "packages/brain/models/manifest.json", "packages/brain/models/labels.json"):
        if not any(n.endswith(suffix) for n in sdist_names):
            raise RuntimeError(f"Sdist missing required file ending with: {suffix}")

    res = subprocess.run([sys.executable, "-m", "twine", "check", str(wheel), str(sdist)])
    if res.returncode != 0:
        raise RuntimeError("twine check failed")
    return [wheel, sdist]


def build() -> list[Path]:
    print(f"Step 2: Building aegis-security-sdk {VERSION} (sdist + py3-none-any wheel)...")
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    res = subprocess.run([sys.executable, "-m", "build", "--outdir", str(DIST_DIR)], cwd=str(ROOT_DIR))
    if res.returncode != 0:
        raise RuntimeError("python -m build failed")
    return _verify_artifacts()


def upload(files: list[Path]) -> None:
    print("\nStep 3: Uploading verified artifacts via Twine...")
    has_env_creds = bool(os.getenv("TWINE_USERNAME") and os.getenv("TWINE_PASSWORD"))
    has_pypirc = (Path.home() / ".pypirc").is_file()
    if not (has_env_creds or has_pypirc):
        print(
            "Missing upload credentials. Set TWINE_USERNAME='__token__' and TWINE_PASSWORD='pypi-...' "
            "or configure ~/.pypirc (recommended: release via GitHub Trusted Publishing)."
        )
        sys.exit(1)

    res = subprocess.run([sys.executable, "-m", "twine", "upload", "--skip-existing", *(str(f) for f in files)])
    if res.returncode != 0:
        sys.exit(res.returncode)
    print("\nPublished to PyPI successfully!")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build + verify pure-Python Aegis SDK release artifacts")
    parser.add_argument("--no-upload", action="store_true", help="Build and validate only, skip upload")
    parser.add_argument("--no-clean", action="store_true", help="Skip clean step")
    args = parser.parse_args()

    if not args.no_clean:
        clean()

    artifacts = build()
    for art in artifacts:
        print(f"  Verified: {art.name} ({art.stat().st_size / 1024:.1f} KB)")

    if not args.no_upload:
        upload(artifacts)
    else:
        print("\nDry run complete. Verified artifacts in dist/ — not uploaded.")
