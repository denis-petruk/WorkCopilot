"""Validated application settings for Ollama, NVIDIA, and Groq résumé processing."""

from __future__ import annotations

import re
import shlex
import stat
from pathlib import Path
from typing import Any, Literal

from pydantic import AliasChoices, Field, PrivateAttr, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.exceptions import SettingsError

from job_automation.infrastructure.llm.resume_parser import DEFAULT_LLM_NUM_CTX, DEFAULT_OLLAMA_NUM_PREDICT
from job_automation.infrastructure.mail.mcp_mail import McpMailError, validate_mcp_command, validate_mcp_url
from job_automation.jobs.ports import GreenhouseBoards
from job_automation.shared.llm import ModelRole

LLMProvider = Literal["ollama", "nvidia", "groq"]
_SAFE_TOOL_NAME = re.compile(r"^[A-Za-z0-9_.:-]+$")


def _setting(default: object, name: str, unprefixed: str | None = None, **limits: Any) -> Any:
    """A setting read as ``JOB_AGENT_<name>`` or under its plain name (``unprefixed`` when that differs)."""
    return Field(default=default, validation_alias=AliasChoices(f"JOB_AGENT_{name}", unprefixed or name), **limits)


def _is_checkout(path: Path) -> bool:
    """A source checkout of this app: a git work tree that holds this settings module."""
    return (path / ".git").exists() and (path / "src/job_automation/entrypoints/config.py").is_file()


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
    """Central configuration for Ollama, NVIDIA, and Groq models and extraction."""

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
        """Resolved model identifier for ``role`` under the active ``llm_provider``."""
        if self.llm_provider == "nvidia":
            chosen = {"MODEL_WRITER": self.nvidia_writer_model, "MODEL_EXTRACT": self.nvidia_extract_model}
            return chosen.get(role, "").strip() or self.nvidia_model.strip()
        if self.llm_provider == "groq":
            return self.groq_model.strip()
        local = {"MODEL_EXTRACT": self.model_extract, "MODEL_WRITER": self.model_writer}
        return local.get(role, self.model_form).strip()

    def for_public_start(self) -> AppSettings:
        """Validate the active provider before processing a file, without changing saved settings."""
        update = self._local_ollama() if self.llm_provider == "ollama" else self._check_cloud()
        settings = self.model_copy(update=update)
        settings._public_start = True
        return settings

    def _check_cloud(self) -> dict[str, str]:
        nvidia = self.llm_provider == "nvidia"
        key, model = (self.nvidia_api_key, self.nvidia_model) if nvidia else (self.groq_api_key, self.groq_model)
        if not key.get_secret_value().strip():
            raise ConfigurationError(f"config:{self.llm_provider}_api_key_required")
        if not model.strip():
            raise ConfigurationError(f"config:{self.llm_provider}_model_required")
        return {}

    def _local_ollama(self) -> dict[str, str]:
        """Only a local Ollama with local models; the settings it is pinned to."""
        host = self.ollama_host.strip().lower()
        local = re.fullmatch(r"https?://(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?/?", host)
        if not local or not 1 <= int(local[2] or 11434) <= 65535:
            raise ConfigurationError("config:local_ollama_required")
        extract = self.model_extract.strip()
        roles = {
            "model_extract": extract,
            "model_writer": self.model_writer.strip() or extract,
            "model_form": self.model_form.strip() or extract,
        }
        for name in roles.values():
            if not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)?(?::[\w.-]+)?", name, re.ASCII) or "cloud" in name.lower():
                raise ConfigurationError("config:local_ollama_required")
        return {**roles, "ollama_host": host.rstrip("/").replace("localhost", "127.0.0.1")}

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
    groq_api_key: SecretStr = _setting(SecretStr(""), "GROQ_API_KEY")
    groq_base_url: str = _setting("https://api.groq.com/openai/v1", "GROQ_BASE_URL")
    groq_model: str = _setting("llama-3.3-70b-versatile", "GROQ_MODEL")
    llm_num_ctx: int = _setting(DEFAULT_LLM_NUM_CTX, "LLM_NUM_CTX", "OLLAMA_NUM_CTX", ge=1)
    llm_timeout_s: float = _setting(180.0, "LLM_TIMEOUT_S", "OLLAMA_TIMEOUT", gt=0)
    ollama_host: str = _setting("http://127.0.0.1:11434", "OLLAMA_HOST")
    ollama_keep_alive: str = _setting("30m", "OLLAMA_KEEP_ALIVE")
    ollama_num_predict: int = _setting(DEFAULT_OLLAMA_NUM_PREDICT, "OLLAMA_NUM_PREDICT", ge=1)
    ollama_temperature: float = _setting(0.0, "OLLAMA_TEMPERATURE", ge=0, le=2)
    ollama_reasoning: bool = _setting(False, "OLLAMA_REASONING")
    writer_temperature: float = _setting(0.3, "WRITER_TEMPERATURE", ge=0, le=2)
    model_extract: str = _setting("qwen3.5:9b", "MODEL_EXTRACT")
    model_writer: str = _setting("", "MODEL_WRITER")
    mail_host: str = _setting("", "MAIL_HOST")
    mail_user: str = _setting("", "MAIL_USER")
    mcp_mail_enabled: bool = _setting(False, "MCP_MAIL_ENABLED")
    mcp_mail_transport: Literal["stdio", "http"] = _setting("stdio", "MCP_MAIL_TRANSPORT")
    mcp_mail_command: str = _setting("", "MCP_MAIL_COMMAND")
    mcp_mail_args: tuple[str, ...] = _setting((), "MCP_MAIL_ARGS")
    mcp_mail_url: str = _setting("", "MCP_MAIL_URL")
    mcp_mail_tool_name: str = _setting("search_messages", "MCP_MAIL_TOOL_NAME", min_length=1)
    mcp_mail_timeout_s: float = _setting(15.0, "MCP_MAIL_TIMEOUT_S", gt=0)
    mcp_mail_poll_attempts: int = _setting(3, "MCP_MAIL_POLL_ATTEMPTS", ge=1)
    mcp_mail_poll_interval_s: float = _setting(2.0, "MCP_MAIL_POLL_INTERVAL_S", ge=0)
    model_form: str = _setting("", "MODEL_FORM")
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

    @field_validator("mcp_mail_command")
    @classmethod
    def _validate_mcp_command(cls, value: str) -> str:
        cmd = value.strip()
        if not cmd:
            return ""
        try:
            validate_mcp_command(cmd, ())
        except McpMailError:
            raise ValueError("mcp_mail_command_unsafe") from None
        return cmd

    @field_validator("mcp_mail_args", mode="before")
    @classmethod
    def _parse_mcp_args(cls, value: Any) -> tuple[str, ...]:
        items: list[Any] | tuple[Any, ...]
        if value is None:
            return ()
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return ()
            if raw.startswith("["):
                import json

                loaded = json.loads(raw)
                if not isinstance(loaded, list):
                    raise ValueError("mcp_mail_args_invalid")
                items = loaded
            elif "," in raw:
                items = [part.strip() for part in raw.split(",") if part.strip()]
            else:
                items = shlex.split(raw)
        elif isinstance(value, list | tuple):
            items = list(value)
        else:
            raise ValueError("mcp_mail_args_invalid")
        out: list[str] = []
        for item in items:
            if not isinstance(item, str) or any(ch in "\x00\n\r" for ch in item):
                raise ValueError("mcp_mail_args_invalid")
            out.append(item)
        return tuple(out)

    @field_validator("mcp_mail_url")
    @classmethod
    def _validate_mcp_url(cls, value: str) -> str:
        url = value.strip()
        if not url:
            return ""
        try:
            validate_mcp_url(url)
        except McpMailError as exc:
            creds = str(exc) == "mail:mcp_url_credentials"
            raise ValueError("mcp_mail_url_credentials_forbidden" if creds else "mcp_mail_url_invalid") from None
        return url

    @field_validator("mcp_mail_tool_name")
    @classmethod
    def _validate_mcp_tool_name(cls, value: str) -> str:
        name = value.strip()
        if not _SAFE_TOOL_NAME.fullmatch(name):
            raise ValueError("mcp_mail_tool_name_invalid")
        return name

    @model_validator(mode="after")
    def _validate_mcp_mail_config(self) -> AppSettings:
        if self.mcp_mail_enabled:
            if self.mcp_mail_transport == "stdio" and not self.mcp_mail_command:
                raise ValueError("mcp_mail_command_required")
            if self.mcp_mail_transport == "http" and not self.mcp_mail_url:
                raise ValueError("mcp_mail_url_required")
        return self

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
    """Pure config check: a forms-on run needs a form model; no network probe (D5)."""
    if forms_enabled and not settings.effective_model_name("MODEL_FORM"):
        raise PreflightError("config:model_form_unset")


def load_env_files() -> None:
    """Fill unset settings from ``./.env`` and the project's own ``.env`` (any working folder); shell exports win."""
    from dotenv import load_dotenv

    load_dotenv(".env")
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")
