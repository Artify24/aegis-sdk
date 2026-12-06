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
    APPROVAL_RECEIPT_SECRET: Optional[str] = None
    APPROVAL_SWEEPER_INTERVAL_SECONDS: float = 10.0
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://localhost:8501",
        "https://aegis-sdk-six.vercel.app",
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
