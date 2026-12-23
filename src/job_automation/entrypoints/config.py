"""Validated application settings."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any, Literal

from pydantic import AliasChoices, Field, PrivateAttr, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.exceptions import SettingsError

from job_automation.infrastructure.llm.resume_parser import DEFAULT_LLM_MAX_TOKENS, DEFAULT_LLM_NUM_CTX
from job_automation.jobs.ports import GreenhouseBoards
from job_automation.shared.llm import ModelRole

LLMProvider = Literal["nvidia"]  # a leftover LLM_PROVIDER naming another one stops with a config error


def _setting(default: object, name: str, unprefixed: str | None = None, **limits: Any) -> Any:
    """A setting read as ``JOB_AGENT_<name>`` or under its plain name (``unprefixed`` when that differs)."""
    return Field(default=default, validation_alias=AliasChoices(f"JOB_AGENT_{name}", unprefixed or name), **limits)


def _is_checkout(path: Path) -> bool:
    """A source checkout of this app: a git work tree that holds this settings module."""
    return (path / ".git").exists() and (path / "src/job_automation/entrypoints/config.py").is_file()


class ConfigurationError(ValueError):
    """Typed startup failure for invalid configuration."""


class AppSettings(BaseSettings):
    """Central configuration for the models and extraction."""

    _public_start: bool = PrivateAttr(default=False)
    _expected_candidate: tuple[str, int] | None = PrivateAttr(default=None)

    @property
    def expected_candidate(self) -> tuple[str, int] | None:
        return self._expected_candidate

    def pin_candidate(self, candidate_id: str, revision: int) -> None:
        if not self._public_start or self._expected_candidate is not None:
            raise ConfigurationError("config:unexpected_candidate")
        self._expected_candidate = candidate_id, revision

    @property
    def public_start(self) -> bool:
        """Set only by the one-PDF command, never by environment or saved preferences."""
        return self._public_start

    def without_public_start(self) -> AppSettings:
        """The same validated settings for a run that asks the owner everything (`auto`)."""
        settings = self.model_copy()
        settings._public_start, settings._expected_candidate = False, None
        return settings

    def effective_model_name(self, role: ModelRole) -> str:
        """Resolved model identifier for ``role``."""
        chosen = {"MODEL_WRITER": self.nvidia_writer_model, "MODEL_EXTRACT": self.nvidia_extract_model}
        return chosen.get(role, "").strip() or self.nvidia_model.strip()

    def for_public_start(self) -> AppSettings:
        """Validate the key and model before processing a file, without changing saved settings."""
        if not self.nvidia_api_key.get_secret_value().strip():
            raise ConfigurationError("config:nvidia_api_key_required")
        if not self.nvidia_model.strip():
            raise ConfigurationError("config:nvidia_model_required")
        settings = self.model_copy()
        settings._public_start = True
        return settings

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
    search_max_requests: int = Field(default=3, ge=1)
    search_backoff_seconds: float = Field(default=2.0, ge=0)
    job_preparation_chunk_size: int = Field(default=32, ge=1, le=32)

    llm_provider: LLMProvider = _setting("nvidia", "LLM_PROVIDER")
    nvidia_api_key: SecretStr = _setting(SecretStr(""), "NVIDIA_API_KEY")
    nvidia_base_url: str = _setting("https://integrate.api.nvidia.com/v1", "NVIDIA_BASE_URL")
    nvidia_model: str = _setting("nvidia/nemotron-3.5-lightning-30b-a3b", "NVIDIA_MODEL")
    # Per role; empty means ``nvidia_model``, which also answers when the role's model is unavailable.
    nvidia_writer_model: str = _setting("nvidia/nemotron-3.5-super-vl-120b-a12b", "NVIDIA_WRITER_MODEL")
    nvidia_extract_model: str = _setting("", "NVIDIA_EXTRACT_MODEL")
    llm_num_ctx: int = _setting(DEFAULT_LLM_NUM_CTX, "LLM_NUM_CTX", ge=1)
    llm_timeout_s: float = _setting(180.0, "LLM_TIMEOUT_S", gt=0)
    llm_max_tokens: int = _setting(DEFAULT_LLM_MAX_TOKENS, "LLM_MAX_TOKENS", ge=1)  # ceiling for one reply
    llm_temperature: float = _setting(0.0, "LLM_TEMPERATURE", ge=0, le=2)
    writer_temperature: float = _setting(0.3, "WRITER_TEMPERATURE", ge=0, le=2)
    greenhouse_boards: GreenhouseBoards | None = None  # None (empty env) = the whole shipped catalog
    greenhouse_concurrency: int = Field(default=8, ge=1, le=32)  # open Greenhouse board/detail requests
    run_title: str = _setting("", "RUN_TITLE")
    run_location: str = _setting("", "RUN_LOCATION")
    run_max_postings: int | None = _setting(None, "RUN_MAX_POSTINGS", ge=1)
    daily_application_cap: int = _setting(10, "DAILY_APPLICATION_CAP", ge=1)  # `auto` stops after this many in a day
    run_form_sites: str | None = _setting(None, "RUN_FORM_SITES")  # comma list; --form-site overrides it
    trace_enabled: bool = _setting(True, "TRACE")
    run_diary_dir: Path | None = _setting(None, "RUN_DIARY_DIR")  # None: docs/run-diary, else the data root

    def diary_dir(self) -> Path:
        """Where the run diary is written: the explicit setting, the source checkout's docs, or the app data root."""
        if self.run_diary_dir is not None:
            return self.run_diary_dir
        checkout = Path(__file__).resolve().parents[3]
        return checkout / "docs/run-diary" if _is_checkout(checkout) else self.app_data_root / "run-diary"

    @field_validator("run_diary_dir")
    @classmethod
    def _validate_diary_dir(cls, path: Path | None) -> Path | None:
        if path is None:
            return None
        resolved = path.expanduser().absolute()
        if ".." in resolved.parts:
            raise ValueError("run_diary_dir_parent_traversal")
        return resolved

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
                if _is_checkout(ancestor):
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
                if "LLM_PROVIDER:literal_error" in errors:
                    raise ConfigurationError(
                        "config:nvidia_only: NVIDIA Build is the only model provider; remove LLM_PROVIDER from .env"
                    ) from None
                raise ConfigurationError(f"invalid JOB_AGENT configuration: {errors}") from None
            raise ConfigurationError("invalid JOB_AGENT settings source") from None


def load_env_files() -> None:
    """Fill unset settings from ``./.env`` and the project's own ``.env`` (any working folder); shell exports win."""
    from dotenv import load_dotenv

    load_dotenv(".env")
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")
