"""
Automated Build & PyArmor Protection Script for Aegis SDK
==========================================================
1. Cleans junk build artifacts and logs.
2. Obfuscates Python source code (packages/ and __init__.py) using PyArmor.
3. Builds an installable protected Wheel (.whl) package in dist/.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
BUILD_OBF_DIR = ROOT_DIR / "build_obf"
DIST_DIR = ROOT_DIR / "dist"

JUNK_ITEMS = [
    ROOT_DIR / "build",
    ROOT_DIR / "dist",
    ROOT_DIR / "dist_package",
    ROOT_DIR / "aegis.egg-info",
    ROOT_DIR / "aegis_sdk.egg-info",
    ROOT_DIR / "aegis_security_sdk.egg-info",
    ROOT_DIR / "pyarmor.bug.log",
    ROOT_DIR / "release_to_pypi.py",
    ROOT_DIR / "publish_protected.py",
    ROOT_DIR / "clean.py",
    BUILD_OBF_DIR,
]


def clean_junk():
    print("🧹 Cleaning junk files and build artifacts...")
    for item in JUNK_ITEMS:
        if item.is_file() or item.is_symlink():
            item.unlink()
            print(f"   Removed file: {item.name}")
        elif item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
            print(f"   Removed directory: {item.name}")

    # Remove top-level __pycache__
    for p in ROOT_DIR.rglob("__pycache__"):
        if ".venv" not in p.parts:
            shutil.rmtree(p, ignore_errors=True)


def build_obfuscated_package():
    clean_junk()

    print("\n🔒 Obfuscating Aegis source code with PyArmor...")

    # PyArmor command targeting ONLY source modules (avoiding .venv scan)
    cmd_pyarmor = [
        sys.executable,
        "-m",
        "pyarmor.cli",
        "gen",
        "-O",
        str(BUILD_OBF_DIR / "aegis"),
        "-r",
        "packages",
        "__init__.py",
    ]

    print(f"Running: {' '.join(cmd_pyarmor)}")
    res = subprocess.run(cmd_pyarmor, cwd=ROOT_DIR)

    if res.returncode != 0:
        print("❌ PyArmor obfuscation failed. Trying pyarmor executable directly...")
        pyarmor_exe = shutil.which("pyarmor") or str(
            ROOT_DIR / ".venv" / "Scripts" / "pyarmor.exe"
        )
        cmd_pyarmor[0:3] = [pyarmor_exe]
        subprocess.run(cmd_pyarmor, cwd=ROOT_DIR, check=True)

    print("✅ PyArmor obfuscation completed.")

    # Move pyarmor_runtime_000000 from inside aegis/ to build_obf root
    # It must be a TOP-LEVEL package in site-packages for `from pyarmor_runtime_000000 import` to work
    runtime_inside_aegis = BUILD_OBF_DIR / "aegis" / "pyarmor_runtime_000000"
    runtime_at_root = BUILD_OBF_DIR / "pyarmor_runtime_000000"
    if runtime_inside_aegis.exists():
        if runtime_at_root.exists():
            shutil.rmtree(runtime_at_root, ignore_errors=True)
        shutil.copytree(str(runtime_inside_aegis), str(runtime_at_root), dirs_exist_ok=True)
        try:
            shutil.rmtree(str(runtime_inside_aegis))
        except Exception:
            pass
        print("✅ Copied pyarmor_runtime_000000 to top-level.")

    print("\n📦 Copying package metadata to build directory...")
    shutil.copy(ROOT_DIR / "pyproject.toml", BUILD_OBF_DIR / "pyproject.toml")
    if (ROOT_DIR / "README.md").exists():
        shutil.copy(ROOT_DIR / "README.md", BUILD_OBF_DIR / "README.md")

    # Write a .gitignore to prevent build/ and egg-info/ from being committed
    gitignore_content = "build/\n*.egg-info/\n__pycache__/\n*.pyc\ndist/\n"
    (BUILD_OBF_DIR / ".gitignore").write_text(gitignore_content)

    print("\n🛠️ Building distribution wheel (.whl)...")
    built_whl = False
    DIST_DIR.mkdir(exist_ok=True)

    # Try uv build first if available
    uv_exe = shutil.which("uv")
    if uv_exe:
        try:
            res = subprocess.run([uv_exe, "build", "--out-dir", str(DIST_DIR), str(BUILD_OBF_DIR)], cwd=ROOT_DIR)
            if res.returncode == 0:
                built_whl = True
        except Exception:
            pass

    # Fallback to pip wheel
    if not built_whl:
        pip_exe = shutil.which("pip")
        cmd_build = [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--wheel-dir",
            str(DIST_DIR),
            str(BUILD_OBF_DIR),
        ] if not pip_exe else [
            pip_exe,
            "wheel",
            "--no-deps",
            "--wheel-dir",
            str(DIST_DIR),
            str(BUILD_OBF_DIR),
        ]
        try:
            res = subprocess.run(cmd_build, cwd=ROOT_DIR)
            if res.returncode == 0:
                built_whl = True
        except Exception as e:
            print(f"⚠️ Wheel build skipped ({e}). Protected source tree in build_obf is ready.")

    if built_whl:
        print(f"\n🎉 Protected Aegis package built successfully in: {DIST_DIR}")
        for whl in DIST_DIR.glob("*.whl"):
            print(f"   👉 {whl.name}")
    else:
        print("\n🎉 Protected Aegis source tree generated successfully in: build_obf")


if __name__ == "__main__":
    build_obfuscated_package()
