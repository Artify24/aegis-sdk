"""Regression tests for Vercel serverless and multi-worker ASGI deployment guards."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.main import validate_deployment_environment


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _clear_deploy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "VERCEL",
        "VERCEL_ENV",
        "VERCEL_REGION",
        "AWS_LAMBDA_FUNCTION_NAME",
        "FUNCTIONS_WORKER_RUNTIME",
        "ENVIRONMENT",
        "AEGIS_ENV",
        "WEB_CONCURRENCY",
        "UVICORN_WORKERS",
        "APP_WORKERS",
        "REDIS_URL",
    ):
        monkeypatch.delenv(var, raising=False)


def test_serverless_artifacts_present() -> None:
    assert (BACKEND_ROOT / "vercel.json").exists()
    assert (BACKEND_ROOT / "api" / "index.py").exists()


@pytest.mark.parametrize(
    ("env_var", "value"),
    [
        ("VERCEL", "1"),
        ("VERCEL_ENV", "preview"),
        ("VERCEL_REGION", "iad1"),
        ("AWS_LAMBDA_FUNCTION_NAME", "aegis-handler"),
        ("FUNCTIONS_WORKER_RUNTIME", "python"),
    ],
)
def test_validate_deployment_environment_allows_serverless(
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    value: str,
) -> None:
    _clear_deploy_env(monkeypatch)
    monkeypatch.setenv(env_var, value)
    monkeypatch.setenv("ENVIRONMENT", "production")

    assert validate_deployment_environment() is True


def test_validate_deployment_environment_ignores_falsey_serverless_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_deploy_env(monkeypatch)
    monkeypatch.setenv("VERCEL", "0")
    monkeypatch.setenv("VERCEL_ENV", "false")
    assert validate_deployment_environment() is False


def test_validate_deployment_environment_requires_redis_for_multiworker_prod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_deploy_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setenv("REDIS_URL", "")

    with pytest.raises(RuntimeError, match="REDIS_URL"):
        validate_deployment_environment()


def test_validate_deployment_environment_allows_multiworker_prod_with_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_deploy_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("UVICORN_WORKERS", "4")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")

    validate_deployment_environment()


def test_validate_deployment_environment_allows_single_worker_prod_and_multiworker_dev(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_deploy_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("WEB_CONCURRENCY", "1")
    validate_deployment_environment()

    _clear_deploy_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    validate_deployment_environment()


def test_quoted_empty_redis_url_and_quoted_settings_fall_back_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import Settings
    from app.middleware.rate_limit import _create_limiter, _resolve_storage_uri
    from app.services.redis_service import effective_redis_url

    monkeypatch.setenv("REDIS_URL", '""')
    assert effective_redis_url() == ""
    assert _resolve_storage_uri() == "memory://"
    assert _create_limiter() is not None

    s = Settings(
        _env_file=None,
        JWT_SECRET='"test-secret"',
        ENVIRONMENT='"production"',
        COOKIE_SECURE='"true"',
        COOKIE_SAMESITE='"none"',
        REDIS_URL='""',
        CORS_ORIGINS='\'["https://aegis-sdk-pi.vercel.app"]\'',
    )
    assert s.JWT_SECRET == "test-secret"
    assert s.ENVIRONMENT == "production"
    assert s.COOKIE_SECURE is True
    assert s.COOKIE_SAMESITE == "none"
    assert s.REDIS_URL is None
    assert s.CORS_ORIGINS == ["https://aegis-sdk-pi.vercel.app"]
