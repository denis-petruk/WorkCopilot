"""Validated application settings for local Ollama résumé extraction."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any, Literal

from pydantic import AliasChoices, Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.exceptions import SettingsError

from job_automation.infrastructure.llm.resume_parser import DEFAULT_LLM_NUM_CTX, DEFAULT_OLLAMA_NUM_PREDICT


class ConfigurationError(ValueError):
    """Typed startup failure for invalid configuration."""


class PreflightError(Exception):
    """Startup check failed before any search, graph or model work (D5)."""

    def __init__(
        self,
        code: Literal[
            "config:model_form_unset",
            "config:model_extract_unset",
            "config:model_writer_unset",
        ],
    ) -> None:
        super().__init__(code)
        self.code = code


class AppSettings(BaseSettings):
    """Central configuration for local Ollama models and extraction."""

    model_config = SettingsConfigDict(
        env_prefix="JOB_AGENT_",
        extra="ignore",
        populate_by_name=True,
        env_ignore_empty=True,
        hide_input_in_errors=True,
        validate_default=True,
    )

    app_data_root: Path = Field(default_factory=lambda: Path.home() / ".local/share/job-automation")
    max_resume_bytes: int = Field(default=10_485_760, ge=1)
    max_resume_pages: int = Field(default=20, ge=1)
    max_extract_chars: int = Field(default=20_000, ge=1)
    max_extract_retries: int = Field(default=1, ge=0)
    artifact_pending_grace_seconds: int = Field(default=3600, ge=0)
    max_job_description_bytes: int = Field(default=131_072, ge=1)
    max_job_model_chars: int = Field(default=12_000, ge=1)
    job_extraction_max_tokens: int = Field(default=1500, ge=1)
    job_lookup_timeout_s: float = Field(default=120.0, gt=0)
    jobspy_max_requests: int = Field(default=3, ge=1)
    jobspy_backoff_seconds: float = Field(default=2.0, ge=0)
    job_preparation_chunk_size: int = Field(default=32, ge=1, le=32)

    llm_num_ctx: int = Field(
        default=DEFAULT_LLM_NUM_CTX,
        ge=1,
        validation_alias=AliasChoices("JOB_AGENT_LLM_NUM_CTX", "OLLAMA_NUM_CTX"),
    )
    llm_timeout_s: float = Field(
        default=180.0,
        gt=0,
        validation_alias=AliasChoices("JOB_AGENT_LLM_TIMEOUT_S", "OLLAMA_TIMEOUT"),
    )
    ollama_host: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias=AliasChoices("JOB_AGENT_OLLAMA_HOST", "OLLAMA_HOST"),
    )
    ollama_keep_alive: str = Field(
        default="30m",
        validation_alias=AliasChoices("JOB_AGENT_OLLAMA_KEEP_ALIVE", "OLLAMA_KEEP_ALIVE"),
    )
    ollama_num_predict: int = Field(
        default=DEFAULT_OLLAMA_NUM_PREDICT,
        ge=1,
        validation_alias=AliasChoices("JOB_AGENT_OLLAMA_NUM_PREDICT", "OLLAMA_NUM_PREDICT"),
    )
    ollama_temperature: float = Field(
        default=0.0,
        ge=0,
        le=2,
        validation_alias=AliasChoices("JOB_AGENT_OLLAMA_TEMPERATURE", "OLLAMA_TEMPERATURE"),
    )
    ollama_reasoning: bool = Field(
        default=False,
        validation_alias=AliasChoices("JOB_AGENT_OLLAMA_REASONING", "OLLAMA_REASONING"),
    )
    writer_temperature: float = Field(
        default=0.3,
        ge=0,
        le=2,
        validation_alias=AliasChoices("JOB_AGENT_WRITER_TEMPERATURE", "WRITER_TEMPERATURE"),
    )
    model_extract: str = Field(
        default="qwen3.5:9b",
        validation_alias=AliasChoices("JOB_AGENT_MODEL_EXTRACT", "MODEL_EXTRACT"),
    )
    model_writer: str = Field(
        default="",
        validation_alias=AliasChoices("JOB_AGENT_MODEL_WRITER", "MODEL_WRITER"),
    )
    mail_host: str = Field(default="", validation_alias=AliasChoices("JOB_AGENT_MAIL_HOST", "MAIL_HOST"))
    mail_user: str = Field(default="", validation_alias=AliasChoices("JOB_AGENT_MAIL_USER", "MAIL_USER"))
    model_form: str = Field(
        default="",
        validation_alias=AliasChoices("JOB_AGENT_MODEL_FORM", "MODEL_FORM"),
    )
    run_title: str = Field(default="", validation_alias=AliasChoices("JOB_AGENT_RUN_TITLE", "RUN_TITLE"))
    run_location: str = Field(default="", validation_alias=AliasChoices("JOB_AGENT_RUN_LOCATION", "RUN_LOCATION"))
    run_max_postings: int | None = Field(
        default=None, ge=1, validation_alias=AliasChoices("JOB_AGENT_RUN_MAX_POSTINGS", "RUN_MAX_POSTINGS")
    )
    trace_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("JOB_AGENT_TRACE", "TRACE"),
    )

    @field_validator("app_data_root")
    @classmethod
    def _validate_data_root(cls, path: Path) -> Path:
        try:
            root = path.expanduser().absolute()
            if ".." in root.parts:
                raise ValueError("app_data_root_parent_traversal")
            for ancestor in (*reversed(root.parents), root):
                try:
                    mode = ancestor.lstat().st_mode
                except FileNotFoundError:
                    break
                if stat.S_ISLNK(mode):
                    raise ValueError("app_data_root_symlink")
                if not stat.S_ISDIR(mode):
                    raise ValueError("app_data_root_not_directory")
                if (ancestor / ".git").exists() and (ancestor / "src/job_automation/entrypoints/config.py").is_file():
                    raise ValueError("app_data_root_inside_checkout")
        except (OSError, RuntimeError):
            raise ValueError("invalid_app_data_root") from None
        return root

    def __init__(self, **values: Any) -> None:
        try:
            super().__init__(**values)
        except (ValidationError, SettingsError) as exc:
            if isinstance(exc, ValidationError):
                errors = ", ".join(
                    f"{'.'.join(map(str, item['loc']))}:{item['type']}"
                    for item in exc.errors(include_url=False, include_input=False, include_context=False)
                )
                raise ConfigurationError(f"invalid JOB_AGENT configuration: {errors}") from None
            raise ConfigurationError("invalid JOB_AGENT settings source") from None


def require_form_model(settings: AppSettings, *, forms_enabled: bool) -> None:
    """Pure config check: a forms-on run needs ``MODEL_FORM``; no network probe (D5)."""
    if forms_enabled and not settings.model_form.strip():
        raise PreflightError("config:model_form_unset")


def preflight_live_bench(settings: AppSettings) -> None:
    """Pure config check for live bench: extract, writer, then form must be set (D6, D7); no probe."""
    if not settings.model_extract.strip():
        raise PreflightError("config:model_extract_unset")
    if not settings.model_writer.strip():
        raise PreflightError("config:model_writer_unset")
    if not settings.model_form.strip():
        raise PreflightError("config:model_form_unset")


def load_env_files() -> None:
    """Fill unset settings from ``./.env`` and the project's own ``.env`` (any working folder); shell exports win."""
    from dotenv import load_dotenv

    load_dotenv(".env")
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")
