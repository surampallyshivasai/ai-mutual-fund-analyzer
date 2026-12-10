import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, SecretStr


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseModel):
    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    database_path: Path = PROJECT_ROOT / "data" / "fundlens.db"
    llm_provider: Literal["none", "gemini", "openai"] = "none"
    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None


def get_settings() -> Settings:
    load_dotenv(PROJECT_ROOT / ".env", override=False)

    database_path = Path(
        os.environ.get(
            "DATABASE_PATH",
            str(PROJECT_ROOT / "data" / "fundlens.db"),
        )
    )
    if not database_path.is_absolute():
        database_path = PROJECT_ROOT / database_path

    return Settings(
        app_env=os.environ.get("APP_ENV", "development").lower(),
        log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        database_path=database_path,
        llm_provider=os.environ.get("LLM_PROVIDER", "none").lower(),
        gemini_api_key=os.environ.get("GEMINI_API_KEY") or None,
        openai_api_key=os.environ.get("OPENAI_API_KEY") or None,
    )
