"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

from dotenv import load_dotenv


class LLMProvider(StrEnum):
    """Supported LLM providers."""

    OPENAI = "openai"
    AZURE_OPENAI = "azure_openai"
    FREELLMAPI = "freellmapi"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"
    FAKE = "fake"


class LogFormat(StrEnum):
    """Supported log output formats."""

    JSON = "json"
    TEXT = "text"


@dataclass(frozen=True)
class LLMConfig:
    """LLM provider and model configuration."""

    provider: LLMProvider = LLMProvider.OPENAI
    model: str = "gpt-4o-mini"
    api_key: str = ""
    temperature: float = 0.0
    max_retries: int = 3
    request_timeout: int = 120
    azure_endpoint: str = ""
    freellmapi_endpoint: str = ""


@dataclass(frozen=True)
class BudgetConfig:
    """Resource budget limits for a single pipeline run."""

    max_tokens_per_run: int = 500_000
    max_wall_time_seconds: int = 3600
    max_loops_per_edge: int = 3


@dataclass(frozen=True)
class LoggingConfig:
    """Logging configuration."""

    level: str = "INFO"
    format: LogFormat = LogFormat.JSON


@dataclass(frozen=True)
class Settings:
    """Top-level application settings."""

    llm: LLMConfig = field(default_factory=LLMConfig)
    judge: LLMConfig = field(default_factory=LLMConfig)
    """LLM-as-judge (§8.2): ideally a different model than the generators."""
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    project_root: Path = field(default_factory=Path.cwd)
    workspaces_dir: Path = field(default_factory=lambda: Path.cwd() / "workspaces")
    data_dir: Path = field(default_factory=lambda: Path.cwd() / "data")

    def with_llm_overrides(
        self, provider: str | None, model: str | None, api_key: str | None = None
    ) -> Settings:
        """Apply a run-level override using credentials for the selected provider."""
        if not (provider or model or api_key):
            return self
        active_provider = LLMProvider(provider) if provider else self.llm.provider
        llm = self.llm
        if active_provider != llm.provider:
            llm = replace(
                llm,
                provider=active_provider,
                model=_default_model(active_provider),
                api_key=_api_key(active_provider),
                azure_endpoint=_azure_endpoint(active_provider),
                freellmapi_endpoint=_freellmapi_endpoint(active_provider),
            )
        return replace(
            self, llm=replace(llm, model=model or llm.model, api_key=api_key or llm.api_key)
        )


# Map each provider to the environment variable holding its API key.
_API_KEY_ENV_VARS: dict[LLMProvider, str] = {
    LLMProvider.OPENAI: "OPENAI_API_KEY",
    LLMProvider.AZURE_OPENAI: "AZURE_OPENAI_API_KEY",
    LLMProvider.FREELLMAPI: "FREELLMAPI_API_KEY",
    LLMProvider.ANTHROPIC: "ANTHROPIC_API_KEY",
    LLMProvider.GOOGLE: "GOOGLE_API_KEY",
    LLMProvider.FAKE: "",
}


def _api_key(provider: LLMProvider) -> str:
    key_var = _API_KEY_ENV_VARS[provider]
    return os.getenv(key_var, "") if key_var else ""


def _azure_endpoint(provider: LLMProvider) -> str:
    return os.getenv("AZURE_OPENAI_ENDPOINT", "") if provider == LLMProvider.AZURE_OPENAI else ""


def _freellmapi_endpoint(provider: LLMProvider) -> str:
    return os.getenv("FREELLMAPI_ENDPOINT", "") if provider == LLMProvider.FREELLMAPI else ""


def _default_model(provider: LLMProvider) -> str:
    if provider == LLMProvider.FREELLMAPI:
        return "auto"
    return "gpt-6.2-sol" if provider == LLMProvider.AZURE_OPENAI else LLMConfig.model


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from environment variables, optionally from a .env file.

    Args:
        env_file: Explicit path to a .env file. If ``None``, looks for ``.env``
                  in the current directory.

    Returns:
        A fully-populated, frozen ``Settings`` instance.
    """
    if env_file and env_file.exists():
        load_dotenv(env_file)
    elif Path(".env").exists():
        load_dotenv()

    provider_str = os.getenv("LLM_PROVIDER", "openai").lower()
    provider = LLMProvider(provider_str)

    llm = LLMConfig(
        provider=provider,
        model=os.getenv("LLM_MODEL") or _default_model(provider),
        api_key=_api_key(provider),
        temperature=float(os.getenv("LLM_TEMPERATURE", "0.0")),
        max_retries=int(os.getenv("LLM_MAX_RETRIES", "3")),
        request_timeout=int(os.getenv("LLM_REQUEST_TIMEOUT", "120")),
        azure_endpoint=_azure_endpoint(provider),
        freellmapi_endpoint=_freellmapi_endpoint(provider),
    )

    judge_provider = LLMProvider((os.getenv("JUDGE_PROVIDER") or provider.value).lower())
    judge = LLMConfig(
        provider=judge_provider,
        model=os.getenv("JUDGE_MODEL")
        or (llm.model if judge_provider == provider else _default_model(judge_provider)),
        api_key=_api_key(judge_provider),
        temperature=float(os.getenv("JUDGE_TEMPERATURE") or "0.0"),
        max_retries=llm.max_retries,
        request_timeout=llm.request_timeout,
        azure_endpoint=_azure_endpoint(judge_provider),
        freellmapi_endpoint=_freellmapi_endpoint(judge_provider),
    )

    budget = BudgetConfig(
        max_tokens_per_run=int(os.getenv("MAX_TOKENS_PER_RUN", "500000")),
        max_wall_time_seconds=int(os.getenv("MAX_WALL_TIME_SECONDS", "3600")),
        max_loops_per_edge=int(os.getenv("MAX_LOOPS_PER_EDGE", "3")),
    )

    log_format_str = os.getenv("LOG_FORMAT", "json").lower()
    logging_cfg = LoggingConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format=LogFormat(log_format_str),
    )

    root = Path.cwd()
    return Settings(
        llm=llm,
        judge=judge,
        budget=budget,
        logging=logging_cfg,
        project_root=root,
        workspaces_dir=Path(os.getenv("WORKSPACES_DIR", str(root / "workspaces"))),
        data_dir=Path(os.getenv("DATA_DIR", str(root / "data"))),
    )
