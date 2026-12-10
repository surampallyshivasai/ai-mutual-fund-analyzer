import pytest

from fundlens.config import get_settings


def test_settings_read_environment_and_resolve_database_path(
    monkeypatch, tmp_path
):
    database_path = tmp_path / "nested" / "fundlens.db"
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("DATABASE_PATH", str(database_path))
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    settings = get_settings()

    assert settings.app_env == "test"
    assert settings.log_level == "DEBUG"
    assert settings.database_path == database_path
    assert settings.llm_provider == "none"
    assert settings.gemini_api_key is None
    assert settings.openai_api_key is None


def test_invalid_environment_is_rejected(monkeypatch):
    monkeypatch.setenv("APP_ENV", "unrecognized")

    with pytest.raises(ValueError):
        get_settings()
