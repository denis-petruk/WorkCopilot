"""One-call job model extraction over chunk text only (S11-06, S11-07)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import fields
from types import SimpleNamespace

import pytest

from job_automation.infrastructure.llm.job_inference import (
    CHUNK_HINTS,
    DENIAL_PATTERNS,
    JobModelExtraction,
    LLMJobModelExtractor,
    RefineCounts,
    _post_processed,
    chunk_jd,
    verbatim_keyword_recall,
    verify_sponsorship,
)
from job_automation.infrastructure.llm.ollama import _parse_structured
from job_automation.jobs.application.pipeline import model_requirements
from job_automation.jobs.domain.models import JobModel
from job_automation.jobs.domain.policies import evidence_lines, match_job
from job_automation.jobs.ports import JobChunks
from job_automation.shared.errors import ExtractionInvalid
from job_automation.shared.llm import (
    LLMCancelled,
    LLMMessage,
    LLMSchemaError,
)
from job_automation.shared.llm_trace import CallCompleted, InferenceMetrics, TraceEvent, TracePublisher
from tests.support.job_extractor_fakes import CHUNKS, LONG, _Port, payload


def test_one_call_with_tagged_chunks_and_one_shot() -> None:  # S11-06
    port = _Port(payload())
    model = asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert len(port.requests) == 1
    *_, example_in, example_out, user = port.requests[0].messages
    assert (example_in.role, example_out.role, user.role) == ("user", "assistant", "user")
    assert user.content == f"<untrusted_job_chunks>\n{CHUNKS.model_dump_json()}\n</untrusted_job_chunks>"
    assert "<" not in user.content.split("\n", 1)[1].rsplit("\n", 1)[0]
    assert model.required_skills[0].min_years == 3


def test_requirements_stay_verbatim_and_absent_fields_empty() -> None:  # S11-07
    model = asyncio.run(LLMJobModelExtractor(_Port(payload())).extract(CHUNKS))
    assert LONG not in model.requirements and model.requirements == ("- 3+ years of Python",)
    assert (model.countries, model.sponsorship, model.clearance_required, model.preferred_skills) == ((), "", False, ())
    assert model == JobModel.model_validate(json.loads(model.model_dump_json()))


@pytest.mark.parametrize(
    ("port", "code", "calls"),
    [(_Port({"title": "x", "unexpected": 1}), "schema", 2)],
)
def test_invalid_output_is_extraction_invalid_after_the_calls(port: _Port, code: str, calls: int) -> None:  # S11-06
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, len(port.requests)) == (code, calls)


def test_cancellation_is_not_a_skip() -> None:  # S11-06
    with pytest.raises(LLMCancelled):
        asyncio.run(LLMJobModelExtractor(_Port(error=LLMCancelled("stop"))).extract(CHUNKS))


def _messages(chunks: JobChunks) -> tuple[LLMMessage, ...]:
    port = _Port(payload())
    asyncio.run(LLMJobModelExtractor(port).extract(chunks))
    return port.requests[0].messages


def _untagged(content: str) -> str:
    return content.removeprefix("<untrusted_job_chunks>\n").removesuffix("\n</untrusted_job_chunks>")


def test_prefix_is_byte_identical_across_postings() -> None:  # FEP-02
    *first, user = _messages(CHUNKS)
    *second, _ = _messages(JobChunks(unlabeled="Synthetic other posting", keywords="Go"))
    assert first == second and len(first) >= 3
    assert all(message.cacheable for message in first) and not user.cacheable
    assert sum(len(message.content) for message in first) <= 3000
    assert JobChunks.model_validate_json(_untagged(user.content)) == CHUNKS


def test_chunk_hints_keys_match_job_chunks() -> None:  # SCE-02
    assert set(CHUNK_HINTS) == set(JobChunks.model_fields)


def test_static_prefix_identical_across_postings_and_le_3000() -> None:  # SCE-02
    *first, user = _messages(CHUNKS)
    *second, _ = _messages(JobChunks(unlabeled="Synthetic other posting", keywords="Go", skills="Rust"))
    assert first == second
    assert sum(len(message.content) for message in first) <= 3000
    assert not user.cacheable and user.content.startswith("<untrusted_job_chunks>")


def test_prompt_lists_hint_per_chunk_key() -> None:  # SCE-02
    system = _messages(CHUNKS)[0].content
    assert all(f"{key}: {hint}" in system for key, hint in CHUNK_HINTS.items())


def test_rules_name_every_job_model_field() -> None:  # FEP-01
    system = _messages(CHUNKS)[0]
    assert system.role == "system"
    assert all(name in system.content for name in [*JobModelExtraction.model_fields, "unlabeled"])


def test_example_output_is_valid_and_verbatim() -> None:  # FEP-01
    *_, example_in, example_out, _ = _messages(CHUNKS)
    example = JobChunks.model_validate_json(_untagged(example_in.content))
    JobModelExtraction.model_validate_json(example_out.content)
    assert example.unlabeled


def test_empty_model_is_invalid() -> None:  # FRF-03
    port = _Port({})
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, len(port.requests)) == ("empty", 2)


def test_v6_payload() -> None:  # JE-01
    port = _Port(payload())
    asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    request, dropped = port.requests[0], {"title", "company", "about_company", "requirements"}
    system, example_out = request.messages[0].content, json.loads(request.messages[-2].content)
    assert request.cache_key == "job-model-extract-v8"
    assert not dropped & set(port.schemas[0].model_json_schema()["properties"])
    assert not dropped & set(example_out) and "countries" in example_out
    assert not any(f"- {key}:" in system.split("Chunk keys")[0] for key in dropped)


def test_v6_fills() -> None:  # JE-01
    model = asyncio.run(LLMJobModelExtractor(_Port(payload())).extract(CHUNKS))
    assert (model.title, model.company) == ("", "") and model.requirements == ("- 3+ years of Python",)


@pytest.mark.parametrize("key", ["title", "company", "requirements"])
def test_v6_echo_key(key: str) -> None:  # JE-01
    port = _Port(payload() | {key: "x"})
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, len(port.requests)) == ("schema", 2)


def test_schema_failure_keeps_the_raw_answer() -> None:  # FRF-04
    with pytest.raises(LLMSchemaError) as schema_error:
        _parse_structured({"parsed": None, "raw": SimpleNamespace(content='{"title": 1')}, JobModel)
    port = _Port(error=schema_error.value)
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, error.value.raw) == ("schema", '{"title": 1')


@pytest.mark.parametrize("degree", [None, "bachelor degree"])
def test_degree_null_or_phrase_validates(degree: str | None) -> None:  # SCE-01
    assert JobModel.model_validate(payload(degree=degree)).degree == degree


def test_evidence_lines_recovers_administrative_cue_lines() -> None:  # S18-02
    chunks = JobChunks(
        requirements="- Must be authorized to work in the US\n- We do not sponsor visas for this role\n"
        "- Active security clearance\n- Bachelor's degree in CS\n- Other"
    )
    model = JobModel(countries=("US",), sponsorship="not_offered", clearance_required=True, degree="Bachelor's")
    got = evidence_lines(model, chunks).requirements
    assert got == (
        "- Must be authorized to work in the US",
        "- We do not sponsor visas for this role",
        "- Active security clearance",
        "- Bachelor's degree in CS",
    )


def test_evidence_lines_administrative_fields_unset_is_a_no_op() -> None:  # S18-02
    chunks = JobChunks(requirements="- authorized to work\n- sponsor\n- clearance\n- degree")
    assert evidence_lines(JobModel(), chunks).requirements == ()


def test_sponsorship_reset_without_denial() -> None:  # S39-03
    chunks = chunk_jd("Requirements\n- 3+ years of Python\n- Relocation support available", ("Python",))
    raw = payload(countries=("CA",), sponsorship="not_offered")
    port = _Port(raw)
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunks))
    assert model.sponsorship == "unknown"
    _, counts, _ = _post_processed(chunks, JobModelExtraction.model_validate(raw))
    assert counts["sponsorship_reset"] == 1
    auth = SimpleNamespace(country_code="CA", authorized=True, requires_sponsorship=True)
    match = match_job(model, (lambda q: True, (auth,)))
    assert match.reason != "hard_visa" and match.route == "proceed"


def test_sponsorship_kept_with_denial() -> None:  # S39-03
    chunks = chunk_jd("Requirements\n- 3+ years of Python\n- We are unable to sponsor work visas", ("Python",))
    raw = payload(countries=("CA",), sponsorship="not_offered")
    port = _Port(raw)
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunks))
    assert model.sponsorship == "not_offered"
    _, counts, _ = _post_processed(chunks, JobModelExtraction.model_validate(raw))
    assert counts["sponsorship_reset"] == 0
    auth = SimpleNamespace(country_code="CA", authorized=True, requires_sponsorship=True)
    match = match_job(model, (lambda q: True, (auth,)))
    assert (match.route, match.reason) == ("skip", "hard_visa")


def test_sponsorship_is_not_offered_kept() -> None:  # S39-03
    chunks = chunk_jd("Requirements\n- 3+ years of Python\n- Visa sponsorship is not offered", ("Python",))
    raw = payload(countries=("CA",), sponsorship="not_offered")
    model = asyncio.run(LLMJobModelExtractor(_Port(raw)).extract(chunks))
    assert model.sponsorship == "not_offered"
    assert verify_sponsorship("not_offered", "Visa sponsorship is not offered") == "not_offered"


def test_sponsorship_mention_not_denial() -> None:  # S39-03
    chunks = chunk_jd(
        "Requirements\n- 3+ years of Python\n- Sponsorship available for qualified candidates",
        ("Python",),
    )
    port = _Port(payload(countries=("CA",), sponsorship="not_offered"))
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunks))
    assert model.sponsorship == "unknown"
    assert verify_sponsorship("not_offered", "Sponsorship available") == "unknown"
    assert len(DENIAL_PATTERNS) == 4
    assert verify_sponsorship("not_offered", ("x" * 2005) + "no sponsorship") == "unknown"


def test_keyword_recall_verbatim_only() -> None:  # S39-03
    chunks = chunk_jd("Requirements\n- 3+ years of Python\n- Experience with CI/CD and RDBMS", ("Python",))
    raw = payload()
    port = _Port(raw)
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunks))
    assert len(port.requests) == 1
    assert {"Python", "CI/CD", "RDBMS"} <= {s.name for s in model.required_skills}
    req_terms = {t.name for g in model_requirements(model).professional for t in g.terms}
    assert {"CI/CD", "RDBMS"} <= req_terms
    assert "CI/CD" in " ".join(model.requirements) and "RDBMS" in " ".join(model.requirements)
    _, counts, _ = _post_processed(chunks, JobModelExtraction.model_validate(raw))
    assert counts["keyword_recalled"] == 2


def test_keyword_not_in_jd_not_added() -> None:  # S39-03
    chunks = chunk_jd(
        "About us\nWe use CI/CD internally.\n"
        "Requirements\n- 3+ years of Python\n- Relational databases and event driven systems",
        ("Python",),
    )
    port = _Port(payload())
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunks))
    assert [s.name for s in model.required_skills] == ["Python"]
    assert verbatim_keyword_recall(model.requirements, chunks.requirements, ("Python",)) == (("Python",), 0)


def test_extract_metrics_omit_deferred_country_inherited() -> None:  # S39-03 / D13
    events: list[TraceEvent] = []
    chunks = chunk_jd("Requirements\n- 3+ years of Python", ("Python",))
    raw = payload(countries=())
    asyncio.run(LLMJobModelExtractor(_Port(raw), trace_publisher=TracePublisher(events.append)).extract(chunks))
    done = [e for e in events if isinstance(e, CallCompleted)]
    assert done[0].metrics is not None
    assert "country_inherited" not in InferenceMetrics.model_fields
    assert "country_inherited" not in {f.name for f in fields(RefineCounts)}
    _, counts, _ = _post_processed(chunks, JobModelExtraction.model_validate(raw))
    assert "country_inherited" not in counts
