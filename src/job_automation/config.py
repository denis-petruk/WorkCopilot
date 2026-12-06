"""Validated application settings for local Ollama résumé extraction."""

from __future__ import annotations

from typing import Any

from pydantic import AliasChoices, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.exceptions import SettingsError


class ConfigurationError(ValueError):
    """Typed startup failure for invalid configuration."""


class AppSettings(BaseSettings):
    """Central configuration for local Ollama models and extraction."""

    model_config = SettingsConfigDict(
        env_prefix="JOB_AGENT_",
        extra="ignore",
        populate_by_name=True,
        env_ignore_empty=True,
    )

    llm_num_ctx: int = Field(
        default=8192,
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
        default=8192,
        ge=1,
        validation_alias=AliasChoices("JOB_AGENT_OLLAMA_NUM_PREDICT", "OLLAMA_NUM_PREDICT"),
    )
    ollama_temperature: float = Field(
        default=0.0,
        ge=0,
        le=2,
        validation_alias=AliasChoices("JOB_AGENT_OLLAMA_TEMPERATURE", "OLLAMA_TEMPERATURE"),
    )
    writer_temperature: float = Field(
        default=0.3,
        ge=0,
        le=2,
        validation_alias=AliasChoices("JOB_AGENT_WRITER_TEMPERATURE", "WRITER_TEMPERATURE"),
    )
    model_extract: str = Field(
        default="",
        validation_alias=AliasChoices("JOB_AGENT_MODEL_EXTRACT", "MODEL_EXTRACT"),
    )
    model_writer: str = Field(
        default="",
        validation_alias=AliasChoices("JOB_AGENT_MODEL_WRITER", "MODEL_WRITER"),
    )
    model_form: str = Field(
        default="",
        validation_alias=AliasChoices("JOB_AGENT_MODEL_FORM", "MODEL_FORM"),
    )

    def __init__(self, **values: Any) -> None:
        try:
            super().__init__(**values)
        except (ValidationError, SettingsError) as exc:
            raise ConfigurationError(f"invalid JOB_AGENT configuration: {exc}") from exc
