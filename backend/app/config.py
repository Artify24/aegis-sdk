from pydantic import field_validator
from pydantic_settings import BaseSettings
from typing import Optional, Union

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

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: Union[str, list[str]]) -> list[str]:
        if isinstance(v, str):
            if v.startswith("[") and v.endswith("]"):
                import json
                try:
                    return json.loads(v)
                except Exception:
                    pass
            return [origin.strip() for origin in v.split(",") if origin.strip()]
        return v
    
    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()
