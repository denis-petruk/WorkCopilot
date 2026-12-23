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


class _Limited(Recorded):
    """A port that is rate limited once before it answers, so every request is sent twice."""

    def __init__(self) -> None:
        super().__init__([{"answers": []}])
        self.attempts: list[str] = []

    async def invoke(self, request: LLMRequest, schema: Any) -> Any:
        self.attempts.append(json.dumps([m.content for m in request.messages]))
        if len(self.attempts) < 2:
            raise LLMUnavailable("synthetic 429", retry_after=1)
        return await super().invoke(request, schema)


class _Answers(BaseModel):
    answers: list[str] = []


@pytest.mark.parametrize("configured", [True, False])
@pytest.mark.parametrize("builder", ["forms", "tailoring", "extraction", "resume"])
def test_every_port_is_guarded_and_guarded_again_on_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, builder: str, configured: bool
) -> None:
    """The retry wraps the guard from outside, so a request sent again after a 429 is masked again."""
    settings, port = AppSettings(app_data_root=tmp_path / "data"), _Limited()

    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr(llm_retry, "_sleep", no_wait)
    monkeypatch.setattr(bootstrap, "_llm_adapter", lambda *_: port)
    given = None if configured else port
    guard: Any
    if builder == "forms":
        guard = bootstrap.build_form_service(settings, llm_port=given).open_writer._llm  # type: ignore[union-attr]
    elif builder == "tailoring":
        database = bootstrap.app_database(settings)
        guard = bootstrap.build_tailoring_service(settings, database, llm_port=given).port.llm  # type: ignore[attr-defined]
    elif builder == "resume":
        guard = bootstrap.build_intake_container(settings, llm_port=given).service._extractor._llm  # type: ignore[attr-defined]
    else:
        guard = bootstrap.model_port(settings, "MODEL_EXTRACT", given=given)
    request = LLMRequest(
        request_id=RequestId("r"), schema_name="x", model_role="MODEL_WRITER", priority=LLMPriority.APPLICATION,
        max_tokens=10, timeout_s=1, messages=(LLMMessage(role="user", content="call 416-555-0147"),),
    )  # fmt: skip
    if configured:
        asyncio.run(guard.invoke(request, _Answers))
    else:  # an injected port gets no retry of its own
        with pytest.raises(LLMUnavailable):
            asyncio.run(guard.invoke(request, _Answers))
    assert len(port.attempts) == (2 if configured else 1)
    assert all("[PHONE]" in sent and "555-0147" not in sent for sent in port.attempts)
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
    assert {metric.name: metric.n for metric in result.metrics}["privacy.withheld_words_sent"] > 0
    assert values.pop("privacy.work_lines_kept") == 1, result.failures  # privacy not bought by dropping work
    assert all(value == 0 for value in values.values()), result.failures
    assert masked and [found for found in masked if found] == []
