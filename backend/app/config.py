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
            "COOKIE_DOMAIN",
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

settings = Settings()
