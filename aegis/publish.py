"""
Aegis SDK — Cython Protected PyPI Publisher (abi3 / Stable ABI)
===============================================================
Builds Qwen 0.5B shard wheels + aegis-security-sdk wheel cleanly (no legacy ONNX wheels):
  1. aegis-brain-qwen-part1..5 — Qwen 0.5B GGUF shards
  2. aegis-brain-qwen          — Qwen aggregator & integrity verifier
  3. aegis-security-sdk        — Cython-compiled SDK + labels/manifest

Usage:
  python publish.py               # build + upload all wheels
  python publish.py --no-upload   # build only (dry run)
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
VERSION = "2.0.0"

EXCLUDE = {
    ".venv", "__pycache__", "dist", "build", "build_obf", "wheel_build",
    "pkg_build", ".pytest_cache", "aegis_audit",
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

# Patterns to skip when staging the SDK (GGUF weights belong in Qwen shard wheels)
_MODEL_SKIP = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo",
    "*.onnx", "*.gguf", "*.bin",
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
            shutil.copytree(item, dest, ignore=_MODEL_SKIP, dirs_exist_ok=True)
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
    package_data={'aegis.packages.brain.models': ['manifest.json', 'labels.json']},
    include_package_data=True,
    cmdclass={
        'build_py': build_py_exclude_sources,
        'bdist_wheel': bdist_wheel_abi3,
    },
)
"""
    (BUILD_DIR / "setup.py").write_text(setup_py)
    print("SDK staged.\n")


def _models_src() -> Path:
    return ROOT_DIR / "packages" / "brain" / "models"


def stage_qwen_wheels():
    """Split Qwen GGUF into 5 sub-100MB chunk wheels and aggregator package."""
    src = _models_src()
    qwen_gguf = src / "aegis-brain-qwen-0.5b-q4_k_m.gguf"
    if not qwen_gguf.exists():
        print("  Qwen GGUF not found, skipping Qwen wheels.")
        return

    print("  Staging Qwen 0.5B sub-100MB model wheels (parts 1-5)...")
    chunk_size = 80_000_000
    file_size = qwen_gguf.stat().st_size
    import hashlib
    hasher = hashlib.sha256()
    with open(qwen_gguf, "rb") as f:
        while block := f.read(4 * 1024 * 1024):
            hasher.update(block)
    expected_sha256 = hasher.hexdigest()

    # Stage parts 1-5
    with open(qwen_gguf, "rb") as src_f:
        for i in range(1, 6):
            wheel_name = f"aegis-brain-qwen-part{i}"
            pkg_name = f"aegis_brain_qwen_part{i}"
            pkg_dir = BUILD_DIR / wheel_name / pkg_name
            pkg_dir.mkdir(parents=True, exist_ok=True)

            chunk_data = src_f.read(chunk_size)
            (pkg_dir / "chunk.bin").write_bytes(chunk_data)
            (pkg_dir / "__init__.py").write_text(f'"""Aegis Brain Qwen Model Shard Part {i}"""\n__version__ = "{VERSION}"\n')

            setup_py = f"""from setuptools import setup
setup(
    name="{wheel_name}",
    version="{VERSION}",
    description="Aegis AI Security - Qwen 0.5B Model Shard {i}/5",
    packages=["{pkg_name}"],
    package_data={{"{pkg_name}": ["chunk.bin"]}},
    include_package_data=True,
    python_requires=">=3.8",
)
"""
            (BUILD_DIR / wheel_name / "setup.py").write_text(setup_py)

    # Master aggregator package
    master_wheel = "aegis-brain-qwen"
    master_pkg = "aegis_brain_qwen"
    master_dir = BUILD_DIR / master_wheel / master_pkg
    master_dir.mkdir(parents=True, exist_ok=True)

    labels_file = src / "labels.json"
    if labels_file.exists():
        shutil.copy2(labels_file, master_dir / "labels.json")

    master_init = f'''"""
Aegis Brain Qwen 0.5B Neural Security Model
Auto-assembles sharded model weights seamlessly on first access.
"""
import os
import sys
import hashlib
import importlib
from pathlib import Path

__version__ = "{VERSION}"
MODEL_FILENAME = "aegis-brain-qwen-0.5b-q4_k_m.gguf"
EXPECTED_SHA256 = "{expected_sha256}"
EXPECTED_SIZE = {file_size}

def _get_cache_dir() -> Path:
    cache_base = os.getenv("AEGIS_CACHE_DIR")
    if cache_base:
        p = Path(cache_base)
    elif os.name == "nt":
        p = Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "aegis" / "models"
    else:
        p = Path.home() / ".cache" / "aegis" / "models"
    p.mkdir(parents=True, exist_ok=True)
    return p

def get_qwen_labels_path() -> str:
    path = Path(__file__).parent / "labels.json"
    if path.exists():
        return str(path)
    return ""

def _verify_file_sha256(path: Path, expected: str) -> bool:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(4 * 1024 * 1024):
            h.update(block)
    return h.hexdigest() == expected


def get_qwen_model_path() -> str:
    cache_dir = _get_cache_dir()
    target_path = cache_dir / MODEL_FILENAME
    if target_path.exists() and target_path.stat().st_size == EXPECTED_SIZE:
        if _verify_file_sha256(target_path, EXPECTED_SHA256):
            return str(target_path)
        target_path.unlink()

    part_modules = [
        "aegis_brain_qwen_part1",
        "aegis_brain_qwen_part2",
        "aegis_brain_qwen_part3",
        "aegis_brain_qwen_part4",
        "aegis_brain_qwen_part5",
    ]
    chunk_paths = []
    for mod_name in part_modules:
        try:
            mod = importlib.import_module(mod_name)
        except ImportError as e:
            raise ImportError(f"Missing required model shard package: {{mod_name}}. Please run: pip install {{mod_name}}") from e
        chunk_file = Path(mod.__file__).parent / "chunk.bin"
        if not chunk_file.exists():
            raise FileNotFoundError(f"Model chunk binary missing in package {{mod_name}} at {{chunk_file}}")
        chunk_paths.append(chunk_file)

    temp_target = target_path.with_suffix(".tmp")
    hasher = hashlib.sha256()
    with open(temp_target, "wb") as outfile:
        for chunk_path in chunk_paths:
            with open(chunk_path, "rb") as infile:
                while block := infile.read(4 * 1024 * 1024):
                    hasher.update(block)
                    outfile.write(block)

    computed_hash = hasher.hexdigest()
    if computed_hash != EXPECTED_SHA256:
        if temp_target.exists():
            temp_target.unlink()
        raise ValueError(
            f"Model integrity verification failed: expected {{EXPECTED_SHA256}}, got {{computed_hash}}"
        )

    temp_target.replace(target_path)
    return str(target_path)
'''
    (master_dir / "__init__.py").write_text(master_init)

    master_setup = f'''from setuptools import setup

setup(
    name="{master_wheel}",
    version="{VERSION}",
    description="Aegis AI Security - Qwen 0.5B Fine-Tuned MicroBrain Neural Engine",
    packages=["{master_pkg}"],
    package_data={{"{master_pkg}": ["labels.json"]}},
    include_package_data=True,
    python_requires=">=3.8",
    install_requires=[
        "aegis-brain-qwen-part1=={VERSION}",
        "aegis-brain-qwen-part2=={VERSION}",
        "aegis-brain-qwen-part3=={VERSION}",
        "aegis-brain-qwen-part4=={VERSION}",
        "aegis-brain-qwen-part5=={VERSION}",
    ],
)
'''
    (BUILD_DIR / master_wheel / "setup.py").write_text(master_setup)


def stage_model_wheels():
    print("Step 2b: Staging Qwen 0.5B model wheels...")
    stage_qwen_wheels()
    print("Model wheels staged.\n")


# ═══════════════════════════════════════════════════════════════════════
#  Manifest generation
# ═══════════════════════════════════════════════════════════════════════

def generate_manifests():
    print("Step 3: Generating checksum manifests...")
    workspace = ROOT_DIR.parent
    if str(workspace) not in sys.path:
        sys.path.insert(0, str(workspace))
    from aegis.packages.brain.model_store import write_manifest

    dev_models = _models_src()
    if dev_models.is_dir():
        dest = write_manifest(str(dev_models), VERSION)
        print(f"  Manifest written: {dest}")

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
    # Build order: parts 1-5, master qwen aggregator, then SDK
    for i in range(1, 6):
        build_model_wheel(f"aegis-brain-qwen-part{i}")
    build_model_wheel("aegis-brain-qwen")
    build_sdk()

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

    def _order_key(p: Path) -> int:
        name = p.name.lower()
        if "part" in name:
            return 1
        elif "brain_qwen" in name:
            return 2
        else:
            return 3

    return sorted(wheels, key=_order_key)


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
    if not token and (ROOT_DIR.parent / "creds").exists():
        for line in (ROOT_DIR.parent / "creds").read_text().splitlines():
            line = line.strip()
            if line.startswith("pypi-"):
                token = line
                break
    if not token:
        print("PYPI_TOKEN env var not set. Set it before uploading.")
        print("  $env:PYPI_TOKEN = 'pypi-...'   (PowerShell)")
        print("  export PYPI_TOKEN='pypi-...'     (bash)")
        sys.exit(1)

    uv = shutil.which("uv")
    if uv:
        result = subprocess.run(
            [uv, "publish", "--token", token, "--check-url", "https://pypi.org/simple/"] + [str(f) for f in files],
        )
    else:
        twine = shutil.which("twine")
        cmd = (
            [twine, "upload", "-u", "__token__", "-p", token, "--skip-existing"]
            if twine else
            [sys.executable, "-m", "twine", "upload", "-u", "__token__", "-p", token, "--skip-existing"]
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
    parser.add_argument("--upload-only", action="store_true", help="Upload existing wheels in dist/ without rebuilding")
    args = parser.parse_args()

    if args.upload_only:
        def _order_key(p: Path) -> int:
            name = p.name.lower()
            if "part" in name:
                return 1
            elif "brain_qwen" in name:
                return 2
            elif "brain_models" in name or "policy_nli" in name:
                return 3
            else:
                return 4
        wheels = sorted(list(DIST_DIR.glob("*.whl")), key=_order_key)
        if not wheels:
            print("No wheels found in dist/ to upload!")
            sys.exit(1)
        upload(wheels)
        sys.exit(0)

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
