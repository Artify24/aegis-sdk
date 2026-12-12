from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings
from typing import Any, Optional, Union


def strip_outer_quotes(val: Optional[str]) -> str:
    """Strip whitespace and matching surrounding single/double quotes from env strings."""
    cleaned = str(val or "").strip()
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


class Settings(BaseSettings):
    MONGODB_URL: str = "mongodb://localhost:27017"
    DATABASE_NAME: str = "aegis_cloud"
    JWT_SECRET: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15  # usually shorter for security
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    REDIS_URL: Optional[str] = None
    APPROVAL_DASHBOARD_HITL_ENABLED: bool = True
    APPROVAL_RECEIPT_PRIVATE_KEY: Optional[str] = None
    APPROVAL_RECEIPT_KEY_ID: Optional[str] = None
    APPROVAL_SWEEPER_INTERVAL_SECONDS: float = 10.0
    ENVIRONMENT: str = "development"
    WEB_CONCURRENCY: int = 1
    COOKIE_SECURE: Optional[bool] = None
    COOKIE_SAMESITE: str = "lax"
    COOKIE_DOMAIN: Optional[str] = None
    CSRF_PROTECTION_ENABLED: bool = True
    WS_TICKET_TTL_SECONDS: int = 30
    ALLOW_WS_QUERY_TOKEN: Optional[bool] = None
    FRONTEND_URL: str = "http://localhost:3000"
    REQUIRE_VERIFIED_EMAIL: bool = False
    EMAIL_BACKEND: str = "console"  # "console" | "smtp"
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM: str = "no-reply@aegis.local"
    SMTP_USE_TLS: bool = True
    AEGIS_DATA_ENCRYPTION_KEY: Optional[str] = None
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://localhost:8501",
    ]

    @model_validator(mode="before")
    @classmethod
    def _clean_quoted_env_values(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        cleaned: dict[str, Any] = {}
        optional_none_if_empty = {
            "REDIS_URL",
            "APPROVAL_RECEIPT_PRIVATE_KEY",
            "APPROVAL_RECEIPT_KEY_ID",
            "COOKIE_SECURE",
            # COOKIE_DOMAIN removed: empty string should remain "" for cross-origin cookies
            "ALLOW_WS_QUERY_TOKEN",
            "SMTP_HOST",
            "SMTP_USER",
            "SMTP_PASSWORD",
            "AEGIS_DATA_ENCRYPTION_KEY",
        }
        for k, v in data.items():
            if isinstance(v, str):
                nv = strip_outer_quotes(v)
                if k in optional_none_if_empty and nv == "":
                    cleaned[k] = None
                else:
                    cleaned[k] = nv
            else:
                cleaned[k] = v
        return cleaned

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: Union[str, list[str]]) -> list[str]:
        if isinstance(v, str):
            v = strip_outer_quotes(v)
            if v.startswith("[") and v.endswith("]"):
                import json
                try:
                    return [strip_outer_quotes(str(item)) for item in json.loads(v) if strip_outer_quotes(str(item))]
                except Exception:
                    pass
            return [strip_outer_quotes(origin) for origin in v.split(",") if strip_outer_quotes(origin)]
        return v
    
    class Config:
        env_file = ".env"
        extra = "ignore"


_WEAK_JWT_SECRETS = frozenset({
    "secret",
    "changeme",
    "password",
    "dev-secret",
    "test-secret",
    "test-jwt-secret-key-for-backend-tests-only",
})


def validate_production_config(cfg: "Settings", *, env_override: Optional[str] = None) -> None:
    """Fail fast on unsafe or missing configuration in staging/production profiles."""
    env_name = strip_outer_quotes(env_override or cfg.ENVIRONMENT or "development").lower()
    if env_name not in ("staging", "production", "prod"):
        return

    errors: list[str] = []
    jwt_sec = strip_outer_quotes(cfg.JWT_SECRET)
    if len(jwt_sec) < 32 or jwt_sec.lower() in _WEAK_JWT_SECRETS:
        errors.append("JWT_SECRET must be at least 32 characters and not a known weak/default value.")

    cors = [str(o).strip() for o in (cfg.CORS_ORIGINS or []) if str(o).strip()]
    if not cors or "*" in cors:
        errors.append("CORS_ORIGINS must be explicitly configured without wildcard '*'.")

    mongo_url = strip_outer_quotes(cfg.MONGODB_URL)
    if not (mongo_url.startswith("mongodb://") or mongo_url.startswith("mongodb+srv://")):
        errors.append("MONGODB_URL must use 'mongodb://' or 'mongodb+srv://'.")

    allow_insecure_local = strip_outer_quotes(
        __import__("os").environ.get("ALLOW_INSECURE_LOCAL_TLS", "false")
    ).lower() in ("1", "true", "yes")
    if env_name in ("production", "prod") and not allow_insecure_local:
        if "localhost" not in mongo_url and "127.0.0.1" not in mongo_url:
            if not (mongo_url.startswith("mongodb+srv://") or "tls=true" in mongo_url.lower() or "ssl=true" in mongo_url.lower()):
                errors.append("Production MONGODB_URL must enable TLS (mongodb+srv:// or tls=true).")

    redis_url = strip_outer_quotes(cfg.REDIS_URL)
    if redis_url:
        if not redis_url.startswith(("redis://", "rediss://", "unix://")):
            errors.append("REDIS_URL must start with 'redis://', 'rediss://', or 'unix://'.")
        elif (
            env_name in ("production", "prod")
            and not allow_insecure_local
            and "localhost" not in redis_url
            and "127.0.0.1" not in redis_url
            and not redis_url.startswith(("rediss://", "unix://"))
        ):
            errors.append("Production REDIS_URL must use TLS ('rediss://').")

    if cfg.COOKIE_SECURE is False:
        errors.append("COOKIE_SECURE cannot be False in staging/production.")

    if errors:
        raise RuntimeError("Invalid production configuration: " + " | ".join(errors))


settings = Settings()
