"""
Aegis SDK — Cython Protected PyPI Publisher (abi3 / Stable ABI)
===============================================================
Builds 3 wheels per release:
  1. aegis-security-sdk     — Cython-compiled code + tokenizers
  2. aegis-brain-models     — core ONNX artifacts (microbrain, router, judge)
  3. aegis-policy-nli       — policy NLI ONNX artifact

Usage:
  python publish.py               # build + upload all 3 wheels
  python publish.py --no-upload   # build only (dry run)
  python publish.py --only-sdk    # build + upload SDK wheel only
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
BUILD_DIR = ROOT_DIR / "build_obf"
DIST_DIR = ROOT_DIR / "dist"

# Version must match pyproject.toml
VERSION = "1.0.3"

EXCLUDE = {
    ".venv", "__pycache__", "dist", "build", "build_obf", "wheel_build",
    "pkg_build", ".pytest_cache",
    "aegis.egg-info", "aegis_sdk.egg-info", "aegis_security_sdk.egg-info",
    "publish.py", "build_package.py", "build_protected_package.py",
    "publish_core.py", "main.py", "requirements.txt", "uv.lock",
    "README.md", "pyproject.toml", "pyarmor.bug.log",
    "tests", "testing", "scripts", ".github", "docs", ".streamlit",
    ".ruff_cache", "htmlcov", ".coverage", ".env", "creds",
}

CLEAN_ITEMS = [
    ROOT_DIR / "build_package.py",
    ROOT_DIR / "build_protected_package.py",
    ROOT_DIR / "publish_core.py",
    ROOT_DIR / "pkg_build",
    ROOT_DIR / "build",
    ROOT_DIR / "dist",
    ROOT_DIR / "aegis.egg-info",
    ROOT_DIR / "aegis_sdk.egg-info",
    ROOT_DIR / "aegis_security_sdk.egg-info",
    ROOT_DIR / "pyarmor.bug.log",
    BUILD_DIR,
    ROOT_DIR.parent / "pyproject.toml",
    ROOT_DIR.parent / "dist_package",
    ROOT_DIR.parent / "dist",
    ROOT_DIR.parent / "build",
    ROOT_DIR.parent / "aegis_security_sdk.egg-info",
]

# Patterns to skip when staging the SDK (model artifacts belong in model wheels)
_MODEL_SKIP = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo",
    "*.onnx",
    "labels.json", "calibration.json", "judge_v2_config.json",
    "microbrain_tokenizer", "router_tokenizer",
    "judge_nli_tokenizer_v2", "policy_nli_tokenizer",
    "manifest.json",
)

# Files to include in aegis-brain-models
_BRAIN_MODEL_FILES = (
    "microbrain_int8.onnx",
    "router_embed_int8.onnx",
    "judge_nli_v2_int8.onnx",
)

_BRAIN_TOKENIZER_DIRS = (
    "microbrain_tokenizer",
    "router_tokenizer",
    "judge_nli_tokenizer_v2",
)

_BRAIN_CONFIG_FILES = (
    "labels.json",
    "calibration.json",
)

# Files to include in aegis-policy-nli
_POLICY_NLI_FILES = (
    "policy_nli_int8.onnx",
)

_POLICY_NLI_TOKENIZER_DIRS = (
    "policy_nli_tokenizer",
)


# ═══════════════════════════════════════════════════════════════════════
#  Clean
# ═══════════════════════════════════════════════════════════════════════

def clean():
    print("Step 1: Cleaning previous build artifacts...")
    for item in CLEAN_ITEMS:
        if item.is_file() or item.is_symlink():
            try:
                item.unlink()
                print(f"   Removed: {item.name}")
            except Exception:
                pass
        elif item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
            print(f"   Removed: {item.name}/")
    for p in ROOT_DIR.rglob("__pycache__"):
        if ".venv" not in str(p):
            shutil.rmtree(p, ignore_errors=True)
    print("Clean done.\n")


# ═══════════════════════════════════════════════════════════════════════
#  SDK wheel (Cython-protected)
# ═══════════════════════════════════════════════════════════════════════

def stage_sdk():
    print("Step 2a: Staging SDK source (excluding model artifacts)...")
    pkg_dir = BUILD_DIR / "aegis"
    pkg_dir.mkdir(parents=True, exist_ok=True)

    for item in ROOT_DIR.iterdir():
        if item.name in EXCLUDE or item.name.startswith("."):
            continue
        dest = pkg_dir / item.name
        if item.is_dir():
            shutil.copytree(item, dest, ignore=_MODEL_SKIP)
        else:
            shutil.copy2(item, dest)

    shutil.copy2(ROOT_DIR / "pyproject.toml", BUILD_DIR / "pyproject.toml")
    if (ROOT_DIR / "README.md").exists():
        shutil.copy2(ROOT_DIR / "README.md", BUILD_DIR / "README.md")

    setup_py = """import glob
from setuptools import setup, find_packages
from setuptools.command.build_py import build_py as _build_py
from wheel.bdist_wheel import bdist_wheel as _bdist_wheel
from Cython.Build import cythonize

class bdist_wheel_abi3(_bdist_wheel):
    def finalize_options(self):
        super().finalize_options()
        self.root_is_pure = False

class build_py_exclude_sources(_build_py):
    def build_module(self, module, module_file, package):
        if module_file.endswith("__init__.py"):
            return super().build_module(module, module_file, package)
        return (None, None)

py_files = glob.glob("aegis/**/*.py", recursive=True)
py_files = [f for f in py_files if not f.endswith("__init__.py")]

ext_modules = cythonize(
    py_files,
    compiler_directives={'language_level': "3", 'always_allow_keywords': True, 'annotation_typing': False},
)

setup(
    name="aegis-security-sdk",
    ext_modules=ext_modules,
    packages=find_packages(),
    package_data={'aegis.packages.brain': ['manifest.json']},
    include_package_data=True,
    cmdclass={
        'build_py': build_py_exclude_sources,
        'bdist_wheel': bdist_wheel_abi3,
    },
)
"""
    (BUILD_DIR / "setup.py").write_text(setup_py)
    print("SDK staged.\n")


# ═══════════════════════════════════════════════════════════════════════
#  Model wheels (pure data, no Cython)
# ═══════════════════════════════════════════════════════════════════════

def _models_src() -> Path:
    return ROOT_DIR / "packages" / "brain" / "models"


def _stage_model_wheel(
    wheel_name: str,
    pkg_name: str,
    onnx_files: tuple[str, ...],
    tokenizer_dirs: tuple[str, ...],
    config_files: tuple[str, ...],
):
    """Stage a single model wheel into build_obf/<wheel_name>/."""
    print(f"  Staging {wheel_name}...")
    stage_dir = BUILD_DIR / wheel_name
    pkg_dir = stage_dir / pkg_name
    pkg_dir.mkdir(parents=True, exist_ok=True)

    src = _models_src()

    for name in onnx_files:
        f = src / name
        if f.exists():
            shutil.copy2(f, pkg_dir / name)

    for name in tokenizer_dirs:
        d = src / name
        if d.is_dir():
            shutil.copytree(d, pkg_dir / name)

    for name in config_files:
        f = src / name
        if f.exists():
            shutil.copy2(f, pkg_dir / name)

    # __init__.py for the package
    (pkg_dir / "__init__.py").write_text("")

    # Minimal setup.py
    setup_py = f"""from setuptools import setup
setup(
    name="{wheel_name}",
    version="{VERSION}",
    packages=["{pkg_name}"],
    package_data={{"{pkg_name}": ["*.onnx", "*.json", "*.txt", "*.model", "**/*"]}},
    include_package_data=True,
)
"""
    (stage_dir / "setup.py").write_text(setup_py)
    return stage_dir


def stage_model_wheels():
    print("Step 2b: Staging model wheels...")

    _stage_model_wheel(
        wheel_name="aegis-brain-models",
        pkg_name="aegis_brain_models",
        onnx_files=_BRAIN_MODEL_FILES,
        tokenizer_dirs=_BRAIN_TOKENIZER_DIRS,
        config_files=_BRAIN_CONFIG_FILES,
    )

    _stage_model_wheel(
        wheel_name="aegis-policy-nli",
        pkg_name="aegis_policy_nli",
        onnx_files=_POLICY_NLI_FILES,
        tokenizer_dirs=_POLICY_NLI_TOKENIZER_DIRS,
        config_files=(),
    )

    print("Model wheels staged.\n")


# ═══════════════════════════════════════════════════════════════════════
#  Manifest generation
# ═══════════════════════════════════════════════════════════════════════

def generate_manifests():
    print("Step 3: Generating checksum manifests...")
    # Add the workspace root so model_store can be imported as aegis.packages.brain.model_store
    workspace = ROOT_DIR.parent
    if str(workspace) not in sys.path:
        sys.path.insert(0, str(workspace))
    from aegis.packages.brain.model_store import write_manifest

    for wheel_name, pkg_name in [
        ("aegis-brain-models", "aegis_brain_models"),
        ("aegis-policy-nli", "aegis_policy_nli"),
    ]:
        pkg_dir = BUILD_DIR / wheel_name / pkg_name
        if pkg_dir.is_dir():
            dest = write_manifest(str(pkg_dir), VERSION)
            print(f"  Manifest written: {dest}")

    # Also write manifest for dev mode (brain/models/)
    dev_models = _models_src()
    if dev_models.is_dir():
        write_manifest(str(dev_models), VERSION)

    print("Manifests done.\n")


# ═══════════════════════════════════════════════════════════════════════
#  Build
# ═══════════════════════════════════════════════════════════════════════

def build_sdk():
    print("Step 4a: Building SDK wheel...")
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-build-isolation", "--no-deps",
         "--wheel-dir", str(DIST_DIR), str(BUILD_DIR)],
        cwd=str(BUILD_DIR),
    )
    if res.returncode != 0:
        print("SDK wheel build failed!")
        sys.exit(1)
    print("SDK wheel built.\n")


def build_model_wheel(wheel_name: str):
    print(f"Step 4b: Building {wheel_name}...")
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    stage_dir = BUILD_DIR / wheel_name
    res = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-build-isolation", "--no-deps",
         "--wheel-dir", str(DIST_DIR), str(stage_dir)],
        cwd=str(stage_dir),
    )
    if res.returncode != 0:
        print(f"{wheel_name} build failed!")
        sys.exit(1)
    print(f"{wheel_name} built.\n")


def build_all():
    build_sdk()
    build_model_wheel("aegis-brain-models")
    build_model_wheel("aegis-policy-nli")

    wheels = list(DIST_DIR.glob("*.whl"))
    if not wheels:
        print("No wheels found in dist/!")
        sys.exit(1)

    print("\nAll wheels built:")
    for f in wheels:
        size_mb = f.stat().st_size / (1024 * 1024)
        print(f"  {f.name}  ({size_mb:.1f} MB)")
        if size_mb > 95:
            print(f"  WARNING: {f.name} is {size_mb:.1f} MB — approaching 100 MiB PyPI limit!")

    return wheels


# ═══════════════════════════════════════════════════════════════════════
#  Upload
# ═══════════════════════════════════════════════════════════════════════

def upload(files):
    print("\nStep 5: Uploading wheels to PyPI...")
    token = (
        os.getenv("PYPI_TOKEN")
        or os.getenv("AEGIS_PYPI_TOKEN")
        or os.getenv("UV_PUBLISH_TOKEN")
        or ""
    ).strip()
    if not token:
        print("PYPI_TOKEN env var not set. Set it before uploading.")
        print("  $env:PYPI_TOKEN = 'pypi-...'   (PowerShell)")
        print("  export PYPI_TOKEN='pypi-...'     (bash)")
        sys.exit(1)

    uv = shutil.which("uv")
    if uv:
        result = subprocess.run(
            [uv, "publish", "--token", token] + [str(f) for f in files],
        )
    else:
        twine = shutil.which("twine")
        cmd = (
            [twine, "upload", "-u", "__token__", "-p", token]
            if twine else
            [sys.executable, "-m", "twine", "upload", "-u", "__token__", "-p", token]
        ) + [str(f) for f in files]
        result = subprocess.run(cmd)

    if result.returncode == 0:
        print("\nPublished to PyPI successfully!")
        print("  pip install aegis-security-sdk")
        print("  uv pip install aegis-security-sdk")
    else:
        print("\nUpload failed. See error above.")


# ═══════════════════════════════════════════════════════════════════════
#  Main
# ═══════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build + publish Aegis SDK wheels")
    parser.add_argument("--no-upload", action="store_true", help="Build only, skip upload")
    parser.add_argument("--no-clean", action="store_true", help="Skip clean step")
    args = parser.parse_args()

    if not args.no_clean:
        clean()

    stage_sdk()
    stage_model_wheels()
    generate_manifests()
    wheels = build_all()

    if not args.no_upload:
        upload(wheels)
    else:
        print("\nDry run complete. Wheels in dist/ — not uploaded.")
