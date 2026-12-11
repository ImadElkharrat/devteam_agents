"""Tests for devteam.config."""

from __future__ import annotations

from pathlib import Path

import pytest

from devteam.config import (
    BudgetConfig,
    LLMConfig,
    LLMProvider,
    LogFormat,
    LoggingConfig,
    Settings,
    load_settings,
)


class TestEnums:
    """LLMProvider and LogFormat enum values."""

    def test_llm_providers(self) -> None:
        assert LLMProvider("openai") == LLMProvider.OPENAI
        assert LLMProvider("anthropic") == LLMProvider.ANTHROPIC
        assert LLMProvider("google") == LLMProvider.GOOGLE
        assert LLMProvider("fake") == LLMProvider.FAKE

    def test_log_formats(self) -> None:
        assert LogFormat("json") == LogFormat.JSON
        assert LogFormat("text") == LogFormat.TEXT

    def test_invalid_provider_raises(self) -> None:
        with pytest.raises(ValueError, match="nonexistent"):
            LLMProvider("nonexistent")


class TestLLMConfig:
    """LLMConfig dataclass defaults and immutability."""

    def test_defaults(self) -> None:
        cfg = LLMConfig()
        assert cfg.provider == LLMProvider.OPENAI
        assert cfg.model == "gpt-4o-mini"
        assert cfg.api_key == ""
        assert cfg.temperature == 0.0
        assert cfg.max_retries == 3
        assert cfg.request_timeout == 120

    def test_frozen(self) -> None:
        cfg = LLMConfig()
        with pytest.raises(AttributeError):
            cfg.model = "other"  # type: ignore[misc]


class TestBudgetConfig:
    def test_defaults(self) -> None:
        cfg = BudgetConfig()
        assert cfg.max_tokens_per_run == 500_000
        assert cfg.max_wall_time_seconds == 3600
        assert cfg.max_loops_per_edge == 3


class TestLoggingConfig:
    def test_defaults(self) -> None:
        cfg = LoggingConfig()
        assert cfg.level == "INFO"
        assert cfg.format == LogFormat.JSON


class TestSettings:
    def test_defaults(self) -> None:
        settings = Settings()
        assert isinstance(settings.llm, LLMConfig)
        assert isinstance(settings.budget, BudgetConfig)
        assert isinstance(settings.logging, LoggingConfig)
        assert isinstance(settings.project_root, Path)
        assert isinstance(settings.workspaces_dir, Path)


class TestLoadSettings:
    """Loading settings from environment variables."""

    def test_defaults_without_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """With no env vars set, defaults should be used."""
        # Clear any existing env vars that might interfere
        for var in [
            "LLM_PROVIDER",
            "LLM_MODEL",
            "OPENAI_API_KEY",
            "LLM_TEMPERATURE",
            "LLM_MAX_RETRIES",
            "LLM_REQUEST_TIMEOUT",
            "MAX_TOKENS_PER_RUN",
            "MAX_WALL_TIME_SECONDS",
            "MAX_LOOPS_PER_EDGE",
            "LOG_LEVEL",
            "LOG_FORMAT",
        ]:
            monkeypatch.delenv(var, raising=False)

        settings = load_settings()
        assert settings.llm.provider == LLMProvider.OPENAI
        assert settings.llm.model == "gpt-4o-mini"
        assert settings.budget.max_loops_per_edge == 3
        assert settings.logging.level == "INFO"

    def test_custom_env_vars(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Environment variables should override defaults."""
        monkeypatch.setenv("LLM_PROVIDER", "anthropic")
        monkeypatch.setenv("LLM_MODEL", "claude-3-opus")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
        monkeypatch.setenv("LLM_TEMPERATURE", "0.7")
        monkeypatch.setenv("MAX_TOKENS_PER_RUN", "100000")
        monkeypatch.setenv("MAX_LOOPS_PER_EDGE", "5")
        monkeypatch.setenv("LOG_LEVEL", "DEBUG")
        monkeypatch.setenv("LOG_FORMAT", "text")

        settings = load_settings()
        assert settings.llm.provider == LLMProvider.ANTHROPIC
        assert settings.llm.model == "claude-3-opus"
        assert settings.llm.api_key == "sk-test-key"
        assert settings.llm.temperature == 0.7
        assert settings.budget.max_tokens_per_run == 100_000
        assert settings.budget.max_loops_per_edge == 5
        assert settings.logging.level == "DEBUG"
        assert settings.logging.format == LogFormat.TEXT

    def test_fake_provider_no_api_key_needed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The fake provider should work without an API key."""
        monkeypatch.setenv("LLM_PROVIDER", "fake")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)

        settings = load_settings()
        assert settings.llm.provider == LLMProvider.FAKE
        assert settings.llm.api_key == ""

    def test_google_provider(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LLM_PROVIDER", "google")
        monkeypatch.setenv("GOOGLE_API_KEY", "google-test-key")

        settings = load_settings()
        assert settings.llm.provider == LLMProvider.GOOGLE
        assert settings.llm.api_key == "google-test-key"

    def test_azure_generator_and_judge(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LLM_PROVIDER", "azure_openai")
        monkeypatch.setenv("LLM_MODEL", "devteam-generator")
        monkeypatch.setenv("JUDGE_PROVIDER", "azure_openai")
        monkeypatch.setenv("JUDGE_MODEL", "devteam-judge")
        monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure-test-key")
        monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")

        settings = load_settings()

        assert settings.llm.provider == settings.judge.provider == LLMProvider.AZURE_OPENAI
        assert settings.llm.model == "devteam-generator"
        assert settings.judge.model == "devteam-judge"
        assert settings.llm.api_key == settings.judge.api_key == "azure-test-key"
        assert settings.llm.azure_endpoint == settings.judge.azure_endpoint
        assert settings.llm.azure_endpoint == "https://example.openai.azure.com/"
        override = settings.with_llm_overrides(None, "alternate-deployment")
        assert override.llm.model == "alternate-deployment"
        assert override.llm.azure_endpoint == settings.llm.azure_endpoint
        assert override.judge == settings.judge

    def test_azure_override_uses_azure_credentials(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure-test-key")
        monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
        settings = Settings(llm=LLMConfig(api_key="openai-test-key"))

        override = settings.with_llm_overrides("azure_openai", None)

        assert override.llm.model == "gpt-6.2-sol"
        assert override.llm.api_key == "azure-test-key"
        assert override.llm.azure_endpoint == "https://example.openai.azure.com/"

    def test_freellmapi_generator_and_judge(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("LLM_PROVIDER", "freellmapi")
        monkeypatch.setenv("FREELLMAPI_API_KEY", "gateway-test-key")
        monkeypatch.setenv("FREELLMAPI_ENDPOINT", "http://127.0.0.1:31415")
        for var in ["LLM_MODEL", "JUDGE_PROVIDER", "JUDGE_MODEL"]:
            monkeypatch.delenv(var, raising=False)

        settings = load_settings()

        assert settings.llm.provider == settings.judge.provider == LLMProvider.FREELLMAPI
        assert settings.llm.model == settings.judge.model == "auto"
        assert settings.llm.api_key == settings.judge.api_key == "gateway-test-key"
        assert settings.llm.freellmapi_endpoint == settings.judge.freellmapi_endpoint
        assert settings.llm.freellmapi_endpoint == "http://127.0.0.1:31415"
        assert Settings().with_llm_overrides("freellmapi", None).llm == settings.llm

    def test_path_overrides(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "d"))
        monkeypatch.setenv("WORKSPACES_DIR", str(tmp_path / "w"))
        settings = load_settings()
        assert settings.data_dir == tmp_path / "d"
        assert settings.workspaces_dir == tmp_path / "w"

    def test_load_from_env_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Settings can be loaded from an explicit .env file."""
        # Clear env vars so the .env file is the only source
        for var in ["LLM_PROVIDER", "LLM_MODEL"]:
            monkeypatch.delenv(var, raising=False)

        env_file = tmp_path / ".env"
        env_file.write_text("LLM_PROVIDER=fake\nLLM_MODEL=test-model\n")

        settings = load_settings(env_file=env_file)
        assert settings.llm.provider == LLMProvider.FAKE
        assert settings.llm.model == "test-model"
