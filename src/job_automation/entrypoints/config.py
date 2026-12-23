"""Validated application settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import AliasChoices, Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from job_automation.jobs.ports import GreenhouseBoards
from job_automation.shared.llm import ModelRole


def _named(default: object, name: str) -> Any:
    """A setting read as ``JOB_AGENT_<name>`` or as the provider's own plain ``name``."""
    return Field(default=default, validation_alias=AliasChoices(f"JOB_AGENT_{name}", name))


def _is_checkout(path: Path) -> bool:
    """A source checkout of this app: a git work tree that holds this settings module."""
    return (path / ".git").exists() and (path / "src/job_automation/entrypoints/config.py").is_file()


class ConfigurationError(ValueError):
    """Typed startup failure for invalid configuration."""


class AppSettings(BaseSettings):
    """Central configuration for the models and extraction."""

    model_config = SettingsConfigDict(
        env_prefix="JOB_AGENT_", extra="ignore", populate_by_name=True, env_ignore_empty=True,
        hide_input_in_errors=True, validate_default=True,
    )  # fmt: skip

    app_data_root: Path = Field(default_factory=lambda: Path.home() / ".local/share/job-automation")
    nvidia_api_key: SecretStr = _named(SecretStr(""), "NVIDIA_API_KEY")
    nvidia_base_url: str = _named("https://integrate.api.nvidia.com/v1", "NVIDIA_BASE_URL")
    nvidia_model: str = _named("nvidia/nemotron-3.5-lightning-30b-a3b", "NVIDIA_MODEL")
    # Per role; empty means ``nvidia_model``. No other model answers when the role's own is unavailable.
    nvidia_writer_model: str = _named("nvidia/nemotron-3.5-super-vl-120b-a12b", "NVIDIA_WRITER_MODEL")
    nvidia_extract_model: str = _named("", "NVIDIA_EXTRACT_MODEL")
    greenhouse_boards: GreenhouseBoards | None = None  # None (empty env) = the whole shipped catalog
    daily_application_cap: int = Field(default=10, ge=1)  # the search ends after this many in a day
    trace_enabled: bool = Field(default=True, validation_alias="JOB_AGENT_TRACE")

    # limits and model call numbers the code reads; not something the owner has to set
    max_resume_bytes: int = Field(default=10_485_760, ge=1)
    max_resume_pages: int = Field(default=20, ge=1)
    llm_num_ctx: int = Field(default=16_384, ge=1)
    llm_timeout_s: float = Field(default=180.0, gt=0)
    llm_max_tokens: int = Field(default=8_192, ge=1)  # ceiling for one reply
    llm_temperature: float = Field(default=0.0, ge=0, le=2)
    writer_temperature: float = Field(default=0.3, ge=0, le=2)

    def effective_model_name(self, role: ModelRole) -> str:
        """Resolved model identifier for ``role``."""
        chosen = {"MODEL_WRITER": self.nvidia_writer_model, "MODEL_EXTRACT": self.nvidia_extract_model}
        return chosen.get(role, "").strip() or self.nvidia_model.strip()

    @field_validator("app_data_root")
    @classmethod
    def _validate_data_root(cls, path: Path) -> Path:
        """Private data goes to no symlinked place and never into the source tree."""
        root = path.expanduser().absolute()
        if ".." in root.parts or root != root.resolve():
            raise ValueError("app_data_root_unsafe")
        if any(map(_is_checkout, (root, *root.parents))):
            raise ValueError("app_data_root_inside_checkout")
        return root

    def __init__(self, **values: Any) -> None:
        try:
            super().__init__(**values)
        except ValidationError as exc:
            errors = ", ".join(
                f"{'.'.join(map(str, item['loc']))}:{item['type']}"
                for item in exc.errors(include_url=False, include_input=False, include_context=False)
            )
            raise ConfigurationError(f"invalid JOB_AGENT configuration: {errors}") from None


def load_env_files() -> None:
    """Fill unset settings from ``./.env`` and the project's own ``.env`` (any working folder); shell exports win."""
    from dotenv import load_dotenv

    load_dotenv(".env")
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")
