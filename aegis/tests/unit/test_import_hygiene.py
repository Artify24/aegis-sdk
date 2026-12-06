"""Unit tests verifying `import aegis` is pure and free of global side effects."""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import aegis

AEGIS_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = AEGIS_ROOT.parent


def test_env_vault_removed_and_explicit_env_helper_exists():
    assert not (AEGIS_ROOT / "packages" / "internal" / "env_vault.py").exists()
    from aegis.packages.internal.env import get_env_value

    assert callable(get_env_value)


def test_package_init_has_no_dotenv_warning_or_logger_overrides():
    init_src = (AEGIS_ROOT / "__init__.py").read_text(encoding="utf-8")
    for forbidden in (
        "load_dotenv",
        "filterwarnings",
        "simplefilter",
        "TRANSFORMERS_",
        "hydrate_environment",
        "setLevel",
    ):
        assert forbidden not in init_src


def test_import_aegis_has_no_global_side_effects_in_clean_subprocess(tmp_path):
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        "AEGIS_TEST_DOTENV_SENTINEL=leaked_from_dotenv\n"
        "GROQ_API_KEY=gsk_sentinel_should_not_load\n",
        encoding="utf-8",
    )

    script = """
import json
import logging
import os
import sys
import warnings

target_loggers = [
    "",
    "httpx",
    "httpcore",
    "langchain",
    "langchain_core",
    "langgraph",
    "openai",
    "groq",
]
before_loggers = {
    name: (logging.getLogger(name).level, logging.getLogger(name).propagate)
    for name in target_loggers
}
before_filters = list(warnings.filters)

import aegis

after_loggers = {
    name: (logging.getLogger(name).level, logging.getLogger(name).propagate)
    for name in target_loggers
}
added_filters = [
    (action, getattr(msg, "pattern", msg), cat.__name__, getattr(mod, "pattern", mod))
    for action, msg, cat, mod, _lineno in warnings.filters
    if (action, msg, cat, mod, _lineno) not in before_filters
]

aegis_logger = logging.getLogger("aegis")
has_null_handler = any(isinstance(h, logging.NullHandler) for h in aegis_logger.handlers)

# Also construct Aegis(verbose=True) and confirm third-party loggers are untouched
agent = aegis.Aegis(name="hygiene-check", verbose=True)
post_init_loggers = {
    name: (logging.getLogger(name).level, logging.getLogger(name).propagate)
    for name in target_loggers
}

print(json.dumps({
    "version": aegis.__version__,
    "sentinel_loaded": "AEGIS_TEST_DOTENV_SENTINEL" in os.environ,
    "groq_loaded": "GROQ_API_KEY" in os.environ,
    "transformers_verbosity_set": "TRANSFORMERS_VERBOSITY" in os.environ,
    "transformers_advisory_set": "TRANSFORMERS_NO_ADVISORY_WARNINGS" in os.environ,
    "loggers_unchanged_import": before_loggers == after_loggers,
    "loggers_unchanged_verbose_init": before_loggers == post_init_loggers,
    "added_filters": added_filters,
    "has_null_handler": has_null_handler,
    "dotenv_imported": "dotenv" in sys.modules,
    "llama_cpp_imported": "llama_cpp" in sys.modules,
    "exports_exist": all(hasattr(aegis, sym) for sym in aegis.__all__),
    "agent_version": agent.version,
}))
"""

    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("TRANSFORMERS_", "AEGIS_", "GROQ_API_KEY"))
    }
    clean_env["PYTHONPATH"] = str(REPO_ROOT)

    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )

    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    payload = json.loads(lines[-1])
    assert payload["version"] == aegis.__version__
    assert payload["agent_version"] == aegis.__version__
    assert payload["sentinel_loaded"] is False
    assert payload["groq_loaded"] is False
    assert payload["transformers_verbosity_set"] is False
    assert payload["transformers_advisory_set"] is False
    assert payload["loggers_unchanged_import"] is True
    assert payload["loggers_unchanged_verbose_init"] is True
    for action, msg, cat, mod in payload["added_filters"]:
        assert mod is None or "langgraph" not in str(mod)
        assert msg is None or "The 'config' parameter should be typed" not in str(msg)
        assert not (action == "ignore" and cat == "UserWarning")
    assert payload["has_null_handler"] is True
    assert payload["dotenv_imported"] is False
    assert payload["llama_cpp_imported"] is False
    assert payload["exports_exist"] is True
