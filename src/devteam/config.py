"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from dotenv import load_dotenv


class LLMProvider(StrEnum):
    """Supported LLM providers."""

    OPENAI = "openai"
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


# Map each provider to the environment variable holding its API key.
_API_KEY_ENV_VARS: dict[LLMProvider, str] = {
    LLMProvider.OPENAI: "OPENAI_API_KEY",
    LLMProvider.ANTHROPIC: "ANTHROPIC_API_KEY",
    LLMProvider.GOOGLE: "GOOGLE_API_KEY",
    LLMProvider.FAKE: "",
}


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

    api_key_var = _API_KEY_ENV_VARS.get(provider, "")
    api_key = os.getenv(api_key_var, "") if api_key_var else ""

    llm = LLMConfig(
        provider=provider,
        model=os.getenv("LLM_MODEL", "gpt-4o-mini"),
        api_key=api_key,
        temperature=float(os.getenv("LLM_TEMPERATURE", "0.0")),
        max_retries=int(os.getenv("LLM_MAX_RETRIES", "3")),
        request_timeout=int(os.getenv("LLM_REQUEST_TIMEOUT", "120")),
    )

    judge_provider = LLMProvider((os.getenv("JUDGE_PROVIDER") or provider.value).lower())
    judge_key_var = _API_KEY_ENV_VARS.get(judge_provider, "")
    judge = LLMConfig(
        provider=judge_provider,
        model=os.getenv("JUDGE_MODEL") or llm.model,
        api_key=os.getenv(judge_key_var, "") if judge_key_var else "",
        temperature=float(os.getenv("JUDGE_TEMPERATURE") or "0.0"),
        max_retries=llm.max_retries,
        request_timeout=llm.request_timeout,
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
