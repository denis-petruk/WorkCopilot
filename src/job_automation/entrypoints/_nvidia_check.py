"""A bounded command for testing a synthetic local-to-NVIDIA timeout fallback."""

from __future__ import annotations

import asyncio
import json
import sys
from time import perf_counter
from typing import Literal

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.exceptions import SettingsError

from job_automation.entrypoints.config import AppSettings, ConfigurationError
from job_automation.infrastructure.llm.nvidia_probe import (
    NVIDIA_PROBE_DEFAULT,
    SYNTHETIC_PROMPT,
    NvidiaProbeError,
    NvidiaProbeModel,
    SyntheticJobProbe,
    probe_nvidia,
)
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMError, LLMPriority, LLMRequest, LLMTimeout


class NvidiaProbeSettings(BaseSettings):
    """Configuration loaded only by the opt-in synthetic probe."""
    model_config = SettingsConfigDict(
        env_prefix="JOB_AGENT_NVIDIA_PROBE_", env_ignore_empty=True, hide_input_in_errors=True,
    )
    api_key: SecretStr | None = Field(default=None, validation_alias="NVIDIA_API_KEY", repr=False, exclude=True)
    model: NvidiaProbeModel = NVIDIA_PROBE_DEFAULT
    timeout_s: float = Field(default=20.0, gt=0, le=120)
    local_budget_s: float = Field(default=5.0, gt=0, le=120)


async def _probe_local(settings: AppSettings, budget: float) -> None:
    local = settings.for_public_start()
    port = OllamaLLMAdapter(local, "MODEL_EXTRACT", local_only_transport=True)
    request = LLMRequest(
        request_id=RequestId("synthetic-model-probe"), prompt=SYNTHETIC_PROMPT, schema_name="SyntheticJobProbe",
        model_role="MODEL_EXTRACT", priority=LLMPriority.ANALYZER, max_tokens=128,
        timeout_s=budget, context_limit=local.llm_num_ctx,
    )
    async with asyncio.timeout(budget):
        response = await port.invoke(request, SyntheticJobProbe)
    if not isinstance(response.parsed, SyntheticJobProbe):
        raise NvidiaProbeError("nvidia:invalid_local_result")


async def _choose_provider(
    probe: NvidiaProbeSettings, local: AppSettings | None
) -> Literal["ollama", "nvidia"]:
    if local is not None:
        try:
            await _probe_local(local, probe.local_budget_s)
        except (LLMTimeout, TimeoutError):
            pass  # Only timeout triggers fallback, never bad config, bad output, or an access error.
        else:
            return "ollama"
    if probe.api_key is None:
        raise NvidiaProbeError("nvidia:key_missing")
    await probe_nvidia(probe.api_key, probe.model, timeout=probe.timeout_s)
    return "nvidia"


def run(*, after_local: bool) -> int:
    started = perf_counter()
    try:
        probe = NvidiaProbeSettings()
        local = AppSettings() if after_local else None
        provider = asyncio.run(_choose_provider(probe, local))
    except NvidiaProbeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ConfigurationError:
        print("nvidia:local_configuration_invalid", file=sys.stderr)
        return 2
    except (ValidationError, SettingsError):
        print("nvidia:probe_configuration_invalid", file=sys.stderr)
        return 2
    except LLMError:
        print("nvidia:local_probe_failed", file=sys.stderr)
        return 1
    print(json.dumps({
        "provider": provider,
        "model": local.model_extract if local is not None and provider == "ollama" else probe.model,
        "synthetic_only": True,
        "elapsed_ms": round((perf_counter() - started) * 1000),
    }))
    return 0
