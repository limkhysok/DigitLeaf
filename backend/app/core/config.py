from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Any
from urllib.parse import quote_plus
from datetime import datetime, timezone, timedelta

# Cambodia Timezone (UTC+7)
CAMBODIA_TZ = timezone(timedelta(hours=7))


def cambodia_now() -> datetime:
    """Cambodia wall-clock time without tzinfo, as the timestamp columns store it."""
    return datetime.now(CAMBODIA_TZ).replace(tzinfo=None)

class Settings(BaseSettings):
    PROJECT_NAME: str = "DigitLeaf"
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    BACKEND_CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ] # Override in .env: BACKEND_CORS_ORIGINS=["http://192.168.x.x:3000","http://localhost:3000"]
    # PostgreSQL Configuration
    POSTGRES_USER: str
    POSTGRES_PASSWORD: str
    POSTGRES_HOST: str
    POSTGRES_PORT: int
    POSTGRES_DB: str
    
    DATABASE_URL: str | None = None

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def assemble_db_connection(cls, v: str | None, info: Any) -> Any:
        if isinstance(v, str) and v:
            return v
        
        # Build from components if not provided
        data = info.data
        user = data.get("POSTGRES_USER")
        # URL encode password to handle special characters like '@'
        password = quote_plus(str(data.get("POSTGRES_PASSWORD")))
        host = data.get("POSTGRES_HOST")
        port = data.get("POSTGRES_PORT")
        db = data.get("POSTGRES_DB")
        
        return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db}"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

settings = Settings()  # type: ignore[call-arg]
