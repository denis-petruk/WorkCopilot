"""Explicit NVIDIA transport probe. Only the fixed synthetic fixture may be sent."""

from __future__ import annotations

import asyncio
import json
from typing import Final, Literal

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr

NvidiaProbeModel = Literal["nvidia/nemotron-3.5-lightning-30b-a3b", "qwen/qwen4-35b-a3b"]
NVIDIA_PROBE_DEFAULT: Final[NvidiaProbeModel] = "nvidia/nemotron-3.5-lightning-30b-a3b"
_ENDPOINT: Final = "https://integrate.api.nvidia.com/v1/chat/completions"
_QWEN: Final = "qwen/qwen4-35b-a3b"
_MAX_RESPONSE: Final = 32_768
SYNTHETIC_PROMPT: Final = (
    'Fixed synthetic test: an imaginary posting at Fixture Grove is for an Example Analyst. '
    'Return only {"company":"Fixture Grove","title":"Example Analyst"} as a JSON object.'
)


class NvidiaProbeError(ValueError):
    """Controlled public diagnostic; never holds a provider response or credential."""


class SyntheticJobProbe(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    company: Literal["Fixture Grove"]
    title: Literal["Example Analyst"]


def _payload(model: NvidiaProbeModel) -> dict[str, object]:
    payload: dict[str, object] = {
        "model": model,
        "messages": [{"role": "user", "content": SYNTHETIC_PROMPT}],
        "stream": False,
        "temperature": 0.1,
        "max_tokens": 128,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if model == _QWEN:  # this model's hosted reference explicitly documents response_format
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "synthetic_job_probe", "schema": SyntheticJobProbe.model_json_schema()},
        }
    return payload


def _status_error(status: int) -> str:
    if status in (401, 403):
        return "nvidia:auth_or_access"
    if status == 429:
        return "nvidia:rate_limited"
    if status >= 500:
        return "nvidia:unavailable"
    if status == 202:
        return "nvidia:unexpected_pending"
    return "nvidia:unexpected_status"


async def probe_nvidia(
    key: SecretStr, model: NvidiaProbeModel, *, timeout: float, transport: httpx.AsyncBaseTransport | None = None
) -> None:
    """Send the fixed synthetic request once. No caller-supplied payload, redirects, or implicit retries."""
    credential = key.get_secret_value().strip()
    if not credential.isascii() or len(credential) > 512 or not all("!" <= c <= "~" for c in credential):
        raise NvidiaProbeError("nvidia:invalid_key")
    if not credential:
        raise NvidiaProbeError("nvidia:key_missing")
    if model not in (NVIDIA_PROBE_DEFAULT, _QWEN):
        raise NvidiaProbeError("nvidia:unsupported_probe_model")
    data = bytearray()
    error: str | None = None
    try:
        async with asyncio.timeout(timeout), httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, trust_env=False, transport=transport,
        ) as client, client.stream(
            "POST", _ENDPOINT, headers={"Authorization": f"Bearer {credential}", "Accept": "application/json"},
            json=_payload(model),
        ) as response:
            if response.status_code != 200:
                raise NvidiaProbeError(_status_error(response.status_code))
            async for block in response.aiter_bytes():
                if len(data) + len(block) > _MAX_RESPONSE:
                    raise NvidiaProbeError("nvidia:response_too_large")
                data.extend(block)
    except (TimeoutError, httpx.TimeoutException):
        error = "nvidia:timeout"
    except httpx.HTTPError:
        error = "nvidia:network"
    if error is not None:
        raise NvidiaProbeError(error)
    try:
        choice = json.loads(data)["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ValueError("incomplete")
        SyntheticJobProbe.model_validate_json(choice["message"]["content"])
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError):
        pass
    else:
        return
    raise NvidiaProbeError("nvidia:invalid_structured_result")
