"""Offline verification of the opt-in NVIDIA diagnostic and its local timeout boundary."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from job_automation.entrypoints import _nvidia_check, app, bootstrap, config
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.nvidia_probe import (
    NVIDIA_PROBE_DEFAULT,
    SYNTHETIC_PROMPT,
    NvidiaProbeError,
    NvidiaProbeModel,
    probe_nvidia,
)
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.shared.llm import LLMSchemaError, LLMTimeout

_KEY = "nvapi-mock-fixture"
_QWEN = "qwen/qwen4-35b-a3b"


def test_dotenv_and_shell_precedence_keep_key_out_of_dumps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    virtual_repo = tmp_path / "repo"
    virtual_repo.mkdir()
    working = tmp_path / "work"
    working.mkdir()
    (virtual_repo / ".env").write_text(f"NVIDIA_API_KEY={_KEY}\nJOB_AGENT_NVIDIA_PROBE_TIMEOUT_S=23\n")
    (working / ".env").write_text(f"JOB_AGENT_NVIDIA_PROBE_MODEL={_QWEN}\n")
    monkeypatch.chdir(working)
    monkeypatch.setattr(config, "__file__", str(virtual_repo / "src/job_automation/entrypoints/config.py"))
    for name in ("NVIDIA_API_KEY", "JOB_AGENT_NVIDIA_PROBE_MODEL", "JOB_AGENT_NVIDIA_PROBE_TIMEOUT_S"):
        # Ensure the previous process state is restored even when the variable was initially absent.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    config.load_env_files()
    settings = _nvidia_check.NvidiaProbeSettings()
    assert settings.api_key is not None and settings.api_key.get_secret_value() == _KEY
    assert settings.model == _QWEN and settings.timeout_s == 23
    assert _KEY not in repr(settings) and "api_key" not in settings.model_dump()
    shell = "nvapi-mock-shell"
    monkeypatch.setenv("NVIDIA_API_KEY", shell)
    config.load_env_files()
    saved = _nvidia_check.NvidiaProbeSettings().api_key
    assert saved is not None and saved.get_secret_value() == shell
    monkeypatch.setenv("JOB_AGENT_NVIDIA_PROBE_MODEL", "invalid-cloud-only-model")
    local = AppSettings().for_public_start()  # unrelated invalid cloud configuration never breaks the main app
    assert isinstance(bootstrap._ollama(local, "MODEL_EXTRACT"), OllamaLLMAdapter)
    assert _KEY not in repr(local) and "api_key" not in local.model_dump()


@pytest.mark.parametrize("model", [NVIDIA_PROBE_DEFAULT, _QWEN])
def test_provider_http_contract_accepts_only_fixed_fixture(model: NvidiaProbeModel) -> None:
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.method == "POST"
        assert str(request.url) == "https://integrate.api.nvidia.com/v1/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {_KEY}"
        body = json.loads(request.content)
        assert body["model"] == model and not body["stream"]
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert body["messages"] == [{"role": "user", "content": SYNTHETIC_PROMPT}]
        assert ("response_format" in body) == (model == _QWEN)
        return httpx.Response(200, json={"choices": [{
            "message": {"content": '{"company":"Fixture Grove","title":"Example Analyst"}'}, "finish_reason": "stop",
        }]})

    asyncio.run(probe_nvidia(SecretStr(_KEY), model, timeout=2, transport=httpx.MockTransport(handle)))
    assert calls == 1


@pytest.mark.parametrize(("status", "expected"), [
    (302, "unexpected_status"), (401, "auth_or_access"), (429, "rate_limited"), (500, "unavailable"),
    (200, "invalid_structured_result"),
])
def test_hosted_errors_do_not_leak_body_or_follow_redirect(status: int, expected: str) -> None:
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, text=_KEY, headers={"Location": "https://example.invalid/"})

    with pytest.raises(NvidiaProbeError, match=f"^nvidia:{expected}$") as captured:
        transport = httpx.MockTransport(handle)
        asyncio.run(probe_nvidia(SecretStr(_KEY), NVIDIA_PROBE_DEFAULT, timeout=2, transport=transport))
    assert calls == 1 and _KEY not in str(captured.value)


@pytest.mark.parametrize(("failure", "expected_status", "server_calls"), [
    (None, 0, 0), (LLMTimeout, 0, 1), (LLMSchemaError, 1, 0),
])
def test_cli_only_uses_opt_in_fallback_on_local_timeout(
    failure: Callable[[str], Exception] | None, expected_status: int, server_calls: int,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    cloud_calls: list[NvidiaProbeModel] = []

    async def local(settings: AppSettings, budget: float) -> None:
        if failure:
            raise failure("mock local error")

    async def cloud(key: SecretStr, model: NvidiaProbeModel, *, timeout: float) -> None:
        assert key.get_secret_value() == _KEY
        cloud_calls.append(model)

    monkeypatch.setenv("NVIDIA_API_KEY", _KEY)
    monkeypatch.setattr(_nvidia_check, "_probe_local", local)
    monkeypatch.setattr(_nvidia_check, "probe_nvidia", cloud)
    assert app.main(["nvidia-check", "--after-local"]) == expected_status
    assert len(cloud_calls) == server_calls
    output = capsys.readouterr()
    assert _KEY not in output.out + output.err
    if expected_status == 0:
        report = json.loads(output.out)
        assert report["provider"] == ("nvidia" if server_calls else "ollama")
        assert report["synthetic_only"] is True
