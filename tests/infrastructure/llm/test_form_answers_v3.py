"""form-answers-v3: one whole-page request, hard_pii gate, caps, resolved fields are context only."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel

from job_automation.forms.domain.profile_answers import PostingContext
from job_automation.forms.ports import AskField, FormRequest
from job_automation.infrastructure.llm.form_answers import (
    FORM_VERSION,
    HardPiiBlocked,
    LLMFormAnswerer,
    PromptCaps,
)
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot


class _Recorder:
    def __init__(self, payload: dict[str, object] | None = None) -> None:
        self.payload = payload or {"answers": []}
        self.requests: list[LLMRequest] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.requests.append(request)
        return LLMResult(
            request_id=request.request_id, parsed=schema.model_validate(self.payload), model_name="fake",
            usage=UsageSnapshot(calls=1),
        )  # fmt: skip


def _posting(summary: str = "Build things.") -> PostingContext:
    return PostingContext(employer="Acme", title="Engineer", country="Canada", source="LinkedIn", summary=summary)


def _request(
    fields: tuple[AskField, ...], *, resume: str = "RESUME-TEXT", posting: str = "POSTING-TEXT"
) -> FormRequest:
    return FormRequest(
        job_id="j1", title="Engineer", company="Acme", fields=(), evidence="PROFILE-FACTS",
        page_fields=fields, resume_text=resume, posting=_posting(posting),
    )  # fmt: skip


def test_form_version_is_v3() -> None:
    assert FORM_VERSION == "form-answers-v3"


def test_answerer_blocks_hard_pii_label() -> None:
    llm = _Recorder()
    request = _request(
        (AskField(id="a", label="Why us?", kind="text"), AskField(id="b", label="Date of birth", kind="text"))
    )
    try:
        asyncio.run(LLMFormAnswerer(llm).answer(request))
    except HardPiiBlocked as exc:
        assert exc.field_ids == ("b",)
    else:
        raise AssertionError("HardPiiBlocked expected")
    assert llm.requests == []


def test_answerer_single_request_has_all_labels_options_and_context() -> None:
    llm = _Recorder({"answers": [{"id": "a", "value": "Yes"}]})
    fields = (
        AskField(id="a", label="Authorized to attend?", kind="select", options=("Yes", "No"), required=True),
        AskField(id="b", label="Why us?", kind="textarea"),
        AskField(id="c", label="Country", kind="select", options=("Canada", "Peru"), resolved=True),
    )
    answers = asyncio.run(LLMFormAnswerer(llm).answer(_request(fields)))
    assert len(llm.requests) == 1
    prompt = llm.requests[0].prompt
    wanted = ("Authorized to attend?", "Why us?", "Country", "Yes; No", "RESUME-TEXT", "POSTING-TEXT", "PROFILE-FACTS")
    for text in wanted:
        assert text in prompt
    assert llm.requests[0].cache_key == "form-answers-v3"
    assert answers == {"a": "Yes"}


def test_answerer_trims_to_prompt_caps() -> None:
    llm = _Recorder()
    fields = tuple(AskField(id=f"f{i}", label=f"Question number {i}", kind="text") for i in range(20))
    request = _request(fields, resume="r" * 200_000, posting="p" * 150_000)
    asyncio.run(LLMFormAnswerer(llm).answer(request))
    caps = PromptCaps()
    sent = llm.requests[0]
    assert len(sent.prompt) <= caps.fields_chars + caps.profile_chars + caps.resume_chars + caps.posting_chars
    assert sent.max_tokens == caps.max_output_tokens == 4096
    assert all(f"Question number {i}" in sent.prompt for i in range(20))


def test_answerer_ignores_answers_for_resolved_fields() -> None:
    llm = _Recorder({"answers": [{"id": "c", "value": "P"}, {"id": "a", "value": "Yes"}, {"id": "zz", "value": "x"}]})
    fields = (
        AskField(id="a", label="Why us?", kind="text"),
        AskField(id="c", label="Country", kind="text", resolved=True),
    )
    assert asyncio.run(LLMFormAnswerer(llm).answer(_request(fields))) == {"c": "P", "a": "Yes"}
