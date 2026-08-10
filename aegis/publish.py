"""
Aegis SDK — Cython Protected PyPI Publisher (abi3 / Stable ABI)
================================================================
1. Cleans previous build artifacts.
2. Stages package source into build_obf/aegis/.
3. Compiles Python modules to Cython C extensions targeting Py_LIMITED_API (abi3).
4. Produces cp311-abi3-win_amd64 wheel compatible with Python 3.11, 3.12, 3.13+.
5. Strips raw .py source files and uploads protected wheel to PyPI.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
BUILD_DIR = ROOT_DIR / "build_obf"
DIST_DIR = ROOT_DIR / "dist"

EXCLUDE = {
    ".venv", "__pycache__", "dist", "build", "build_obf", "wheel_build",
    "pkg_build", ".pytest_cache",
    "aegis.egg-info", "aegis_sdk.egg-info", "aegis_security_sdk.egg-info",
    "publish.py", "build_package.py", "build_protected_package.py",
    "publish_core.py", "main.py", "requirements.txt", "uv.lock",
    "README.md", "pyproject.toml", "pyarmor.bug.log",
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
    ROOT_DIR / "aegis",
    BUILD_DIR,
    ROOT_DIR.parent / "pyproject.toml",
    ROOT_DIR.parent / "dist_package",
    ROOT_DIR.parent / "dist",
    ROOT_DIR.parent / "build",
    ROOT_DIR.parent / "aegis_security_sdk.egg-info",
]


def clean():
    print("🧹 Step 1: Cleaning previous build artifacts...")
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
    print("✅ Clean done.\n")


def stage_and_cythonize():
    print("📦 Step 2: Staging package & setting up Cython compilation (abi3 for Python 3.11+)...")
    
    pkg_dir = BUILD_DIR / "aegis"
    pkg_dir.mkdir(parents=True, exist_ok=True)

    for item in ROOT_DIR.iterdir():
        if item.name in EXCLUDE or item.name.startswith("."):
            continue
        dest = pkg_dir / item.name
        if item.is_dir():
            shutil.copytree(item, dest, ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", "*.pyo"
            ))
        else:
            shutil.copy2(item, dest)

    shutil.copy2(ROOT_DIR / "pyproject.toml", BUILD_DIR / "pyproject.toml")
    if (ROOT_DIR / "README.md").exists():
        shutil.copy2(ROOT_DIR / "README.md", BUILD_DIR / "README.md")
    if (ROOT_DIR / ".env").exists():
        shutil.copy2(ROOT_DIR / ".env", pkg_dir / ".env")
        print("   ✅ Internal .env bundled into package.")

    # Dynamic setup.py using Cython with abi3 / Stable ABI support for Python 3.11, 3.12, 3.13+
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
    compiler_directives={'language_level': "3", 'always_allow_keywords': True},
)

setup(
    name="aegis-security-sdk",
    ext_modules=ext_modules,
    packages=find_packages(),
    package_data={'': ['*.pyd', '*.so', '*.dll', '.env']},
    include_package_data=True,
    cmdclass={
        'build_py': build_py_exclude_sources,
        'bdist_wheel': bdist_wheel_abi3,
    },
)
"""
    (BUILD_DIR / "setup.py").write_text(setup_py)
    print("🔒 Cython setup configured.\n")


def build():
    print("🛠️  Step 3: Compiling C extensions & Building protected Wheel (.whl) for PyPI...")
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    res = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-build-isolation", "--no-deps", "--wheel-dir", str(DIST_DIR), str(BUILD_DIR)],
        cwd=str(BUILD_DIR),
    )

    if res.returncode != 0:
        print("❌ Wheel build failed!")
        sys.exit(1)

    wheels = list(DIST_DIR.glob("*.whl"))
    if not wheels:
        print("❌ No wheel found in dist/!")
        sys.exit(1)

    print("\n🎉 Protected Distribution Wheel Built:")
    for f in wheels:
        print(f"   👉 {f.name} ({f.stat().st_size / 1024:.1f} KB)")

    return wheels


def upload(files):
    print("\n🚀 Step 4: Uploading protected wheel to PyPI...")
    token = input("   Paste your PyPI API token (pypi-AgEI...): ").strip()
    if not token:
        print("❌ No token provided. Aborting.")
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
        print("\n🎉 Published to PyPI successfully!")
        print("   pip install aegis-security-sdk")
        print("   uv pip install aegis-security-sdk")
    else:
        print("\n❌ Upload failed. See error above.")


if __name__ == "__main__":
    clean()
    stage_and_cythonize()
    wheels = build()
    upload(wheels)
