"""Every model port bootstrap builds goes through the egress guard, and clean sources never trigger it."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from evals.dataset import load
from evals.stages import privacy
from job_automation.candidate.domain.identity import candidate_identifiers
from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.locking.local_lock import job_locks
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared import egress, llm_retry
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMMessage, LLMPriority, LLMRequest, LLMUnavailable
from job_automation.tailoring.domain.documents import without_contact_header
from tests.support.sample_data import Recorded, build_candidate, sample_forms_candidate

_RESUME = "# Mina Doe\nToronto, ON | 416-555-0147 | mina@example.test | github.com/minadoe\n\n## Summary\nBackend."


def test_the_contact_header_never_reaches_a_model() -> None:
    assert without_contact_header(_RESUME) == "## Summary\nBackend."
    assert without_contact_header("## Summary\nBackend.") == "## Summary\nBackend."
    assert without_contact_header("# Mina Doe\nmina@example.test") == ""


def test_known_identifiers_come_from_the_confirmed_profile() -> None:
    known = candidate_identifiers(build_candidate(sample_forms_candidate()))
    assert known.emails == ("mina@example.test",) and known.names[0].count(" ") >= 1


class _Sent(Recorded):
    def __init__(self) -> None:
        super().__init__([{"answers": []}])
        self.text = ""

    async def invoke(self, request: LLMRequest, schema: Any) -> Any:
        self.text += json.dumps([m.content for m in request.messages])
        return await super().invoke(request, schema)


@pytest.mark.parametrize("builder", ["forms", "tailoring", "extraction", "adapter"])
def test_builders_guard_injected_and_configured_ports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, builder: str
) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    port = _Sent()
    monkeypatch.setattr(bootstrap, "_llm_adapter", lambda *_: port)

    async def refuse(_: Any) -> Any:
        return False

    if builder == "forms":
        built = bootstrap.build_forms_container(settings, database, pause=refuse, review=refuse, llm_port=port)
        guard = built.service.port.llm  # type: ignore[attr-defined]
    elif builder == "tailoring":
        guard = bootstrap.build_tailoring_container(settings, database, llm_port=port).service.port.llm  # type: ignore[attr-defined]
    elif builder == "extraction":
        guard = bootstrap.build_extraction_pipeline(settings, llm_port=port).llm
    else:
        guard = bootstrap._shared_extraction_port(settings, llm_port=None, lock=job_locks(tmp_path)[1])
    request = LLMRequest(
        request_id=RequestId("r"), schema_name="x", model_role="MODEL_FORM", priority=LLMPriority.APPLICATION,
        max_tokens=10, timeout_s=1, messages=(LLMMessage(role="user", content="call 416-555-0147"),),
    )  # fmt: skip

    class _Answers(BaseModel):
        answers: list[str] = []

    asyncio.run(guard.invoke(request, _Answers))
    assert "[PHONE]" in port.text and "555-0147" not in port.text
    traces = "".join(p.read_text() for p in (settings.app_data_root / "traces").glob("*.jsonl"))
    assert '"egress.masked"' in traces and "555-0147" not in traces


def test_the_normal_path_never_trips_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Load, extraction, tailoring, revision and both form model paths on clean sources mask nothing."""
    masked: list[dict[str, int]] = []
    real = egress.mask

    def counting(text: str, identifiers: egress.Identifiers) -> tuple[str, Counter[str]]:
        clean, kinds = real(text, identifiers)
        masked.append(dict(kinds))
        return clean, kinds

    monkeypatch.setattr(egress, "mask", counting)
    result = privacy.run(load())
    values = {metric.name: metric.value for metric in result.metrics}
    assert values.pop("privacy.work_lines_kept") == 1, result.failures  # privacy not bought by dropping work
    assert all(value == 0 for value in values.values()), result.failures
    assert masked and [found for found in masked if found] == []


@pytest.mark.parametrize("builder", ["tailoring", "forms"])
def test_the_guard_sees_every_retried_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, builder: str
) -> None:
    """The retry wraps the guard from outside, so a request sent again after a 429 is masked again."""
    settings = AppSettings(app_data_root=tmp_path / "data")
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()

    class _Limited(_Sent):
        def __init__(self) -> None:
            super().__init__()
            self.attempts: list[str] = []

        async def invoke(self, request: LLMRequest, schema: Any) -> Any:
            self.attempts.append(json.dumps([m.content for m in request.messages]))
            if len(self.attempts) < 3:
                raise LLMUnavailable("synthetic 429", retry_after=1)
            return await super().invoke(request, schema)

    async def no_wait(_: float) -> None:
        return None

    async def refuse(_: Any) -> Any:
        return False

    port = _Limited()
    monkeypatch.setattr(llm_retry, "_async_sleep", no_wait)
    monkeypatch.setattr(bootstrap, "_llm_adapter", lambda *_: port)
    if builder == "tailoring":
        built = bootstrap.build_tailoring_container(settings, database).service.port.llm  # type: ignore[attr-defined]
    else:
        built = bootstrap.build_forms_container(
            settings, database, pause=refuse, review=refuse
        ).service.port.llm  # type: ignore[attr-defined]
    request = LLMRequest(
        request_id=RequestId("r"), schema_name="x",
        model_role="MODEL_WRITER" if builder == "tailoring" else "MODEL_FORM", priority=LLMPriority.APPLICATION,
        max_tokens=10, timeout_s=1, messages=(LLMMessage(role="user", content="call 416-555-0147"),),
    )  # fmt: skip

    class _Answers(BaseModel):
        answers: list[str] = []

    asyncio.run(built.invoke(request, _Answers))
    assert len(port.attempts) == 3
    assert all("[PHONE]" in sent and "555-0147" not in sent for sent in port.attempts)
