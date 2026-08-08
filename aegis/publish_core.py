"""
One-Click Publisher for Core Aegis SDK
======================================
1. Removes all excess/temp scripts and build artifacts.
2. Obfuscates the Aegis core code with PyArmor.
3. Formats build_obf so pyproject.toml is at the repository ROOT.
4. Force-pushes directly to https://github.com/Artify24/core-aegis-sdk.git
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
BUILD_OBF_DIR = ROOT_DIR / "build_obf"
REPO_URL = "https://github.com/Artify24/core-aegis-sdk.git"

EXCESS_ITEMS = [
    ROOT_DIR / "release_to_pypi.py",
    ROOT_DIR / "publish_protected.py",
    ROOT_DIR / "clean.py",
    ROOT_DIR / "pyarmor.bug.log",
    ROOT_DIR / "dist",
]


def clean_excess():
    print("🧹 Cleaning excess scripts and temporary build artifacts...")
    for item in EXCESS_ITEMS:
        if item.is_file() or item.is_symlink():
            item.unlink()
            print(f"   Removed excess file: {item.name}")
        elif item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
            print(f"   Removed excess directory: {item.name}")


def publish():
    clean_excess()

    print("\n🛠️ Step 1: Building PyArmor protected Aegis core package...")
    res = subprocess.run([sys.executable, "build_protected_package.py"], cwd=ROOT_DIR)
    if res.returncode != 0:
        print("❌ Build failed!")
        return

    print("\n🧹 Step 2: Preparing git repo inside build_obf...")
    git_dir = BUILD_OBF_DIR / ".git"
    if git_dir.exists():
        shutil.rmtree(git_dir, ignore_errors=True)

    # Initialize clean git inside build_obf
    subprocess.run(["git", "init"], cwd=BUILD_OBF_DIR, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=BUILD_OBF_DIR, check=True)
    subprocess.run(
        ["git", "add", "pyproject.toml", "README.md", ".gitignore", "aegis", "pyarmor_runtime_000000"],
        cwd=BUILD_OBF_DIR,
        check=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "Publish obfuscated Aegis Core SDK v0.1.0"],
        cwd=BUILD_OBF_DIR,
        check=True,
    )
    subprocess.run(
        ["git", "remote", "add", "origin", REPO_URL],
        cwd=BUILD_OBF_DIR,
        check=True,
    )

    print(f"\n🚀 Step 3: Force pushing protected code to {REPO_URL}...")
    subprocess.run(
        ["git", "push", "-u", "origin", "main", "--force"],
        cwd=BUILD_OBF_DIR,
        check=True,
    )

    print("\n🎉 SUCCESS! Aegis Core SDK is published to GitHub!")
    print("Developers can now install it anywhere with:")
    print("   uv pip install git+https://github.com/Artify24/core-aegis-sdk.git")
    print("   or")
    print("   pip install git+https://github.com/Artify24/core-aegis-sdk.git")


if __name__ == "__main__":
    publish()
