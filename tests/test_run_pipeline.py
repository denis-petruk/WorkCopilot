"""Bounded run loop up to the first tailored posting (S11-02, S11-09)."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, replace
from typing import Any

import pytest

from job_automation.forms.service import FormError
from job_automation.jobs.contracts import SearchQuery
from job_automation.jobs.models import Job, JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.jobs.pipeline import (
    FormOutcome,
    FormStatus,
    JobChunks,
    JobModel,
    PageRead,
    PipelinePorts,
    SkillReq,
    posting_key,
    run_pipeline,
)
from job_automation.shared.errors import ExtractionInvalid
from job_automation.shared.llm import LLMError
from job_automation.tailoring.documents import TailoringError

FULL = "Requirements\n- 3+ years of Python\n" + "Synthetic platform work for example customers. " * 15
QUERY = SearchQuery(
    query_ordinal=0, title="Python Developer", country_code="CA", work_mode="remote", providers=("indeed",)
)


def posting(name: str, description: str | None = FULL) -> ProviderPosting:
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id=name),
            url=f"https://www.indeed.com/viewjob?jk={name}",
        ),
        facts=JobPostingFacts(title="Python Developer", company=f"Example {name}", remote_country_codes=()),
        description=description,
        description_issue=None if description else "missing",
        apply_url=f"https://jobs.example.test/{name}",
    )


@dataclass(frozen=True)
class _Auth:
    country_code: str
    authorized: bool = True
    requires_sponsorship: bool | None = False


class _Fakes:
    def __init__(self, postings: list[ProviderPosting], *, tailor_error: bool = False) -> None:
        self.postings, self.tailor_error = postings, tailor_error
        self.queries: list[SearchQuery] = []
        self.urls: list[str] = []
        self.extracted: list[str] = []
        self.tailored: list[Job] = []
        self.recorded: list[tuple[str, str, str | None]] = []
        self.files: dict[tuple[str, str], Any] = {}
        self.applied_names = {"applied"}
        self.seen_keys = {posting_key(posting("seen-before")): "skipped"}

    async def search(self, query: SearchQuery) -> list[ProviderPosting]:
        self.queries.append(query)
        return self.postings[query.offset : query.offset + 10]

    async def read(self, url: str) -> PageRead:
        self.urls.append(url)
        if url.endswith("dead"):
            return PageRead(status=404, final_url=url)
        return PageRead(status=200, final_url=url, blocks=("Welcome\nSearch jobs",))

    async def extract(self, chunks: JobChunks) -> JobModel:
        self.extracted.append(chunks.requirements)
        if "bad-extraction" in chunks.requirements:
            raise ExtractionInvalid("schema", "{not json")
        countries = ("US",) if "match-fail" in chunks.requirements else ("CA",)
        return JobModel(countries=countries, required_skills=(SkillReq(name="Python"),))

    async def tailor(self, job: Job) -> dict[str, str]:
        self.tailored.append(job)
        if self.tailor_error:
            raise RuntimeError("writer down")
        return {"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"}

    def ports(self) -> PipelinePorts:
        async def no_sleep(_: float) -> None:
            return None

        return PipelinePorts(
            run_id="run-1",
            query=QUERY,
            search=self.search,
            seen=lambda keys: {k: v for k, v in self.seen_keys.items() if k in keys},
            record=lambda fp, url, outcome, reason, run: self.recorded.append((fp, outcome, reason)),
            applied=lambda item: item.alias.source.provider_job_id in self.applied_names,
            jd_page=self,
            locate_jd=lambda read: "jd_unreachable" if (read.status or 0) >= 400 else "jd_not_found",
            chunk=lambda text: JobChunks(requirements=text),
            extractor=self,
            evidence=lambda: ((lambda q: True), (_Auth("CA"),)),
            tailor=self.tailor,
            write=lambda key, name, data: self.files.__setitem__((key, name), data),
            sleep=no_sleep,
        )


def _fixture() -> list[ProviderPosting]:
    return [
        posting("seen-before"),
        posting("applied"),
        posting("dead", None),
        posting("no-jd", "Too short"),
        posting("bad-extraction", FULL + "bad-extraction"),
        posting("match-fail", FULL + "match-fail"),
        posting("match-fail", FULL + "match-fail"),
        posting("good"),
        posting("never-reached"),
    ]


def test_s11_09_run_stops_at_the_first_stop_in_ranked_order() -> None:  # S11-09, S11-02
    fakes = _Fakes(_fixture())
    report = asyncio.run(run_pipeline(fakes.ports(), max_requests=3, backoff=0.0))
    assert [(o.last_step, o.reason) for o in report.postings] == [
        ("precheck", "duplicate"),
        ("precheck", "applied"),
        ("jd", "jd_unreachable"),
        ("jd", "jd_not_found"),
        ("extract", "extraction_invalid"),
        ("match", "hard_country"),
        ("precheck", "duplicate"),
        ("tailored", None),
        ("match", "outranked"),  # same coverage as "good", later in the batch
    ]
    assert (report.stopped, report.last_step, report.jobspy_requests, report.model_calls) == (
        "after_tailoring", "tailored", 1, 5
    )
    assert (len(fakes.queries), len(fakes.extracted), len(fakes.tailored)) == (1, 4, 1)
    assert fakes.urls == ["https://jobs.example.test/dead", "https://jobs.example.test/no-jd"]
    good = report.postings[-2].key
    assert {name for key, name in fakes.files if key == good} == {
        "jd.json", "chunks.json", "job.json", "match.json", "resume.txt", "letter.txt"
    }
    assert fakes.files[("", "report.json")]["stopped"] == "after_tailoring"
    assert good in report.next_step and fakes.recorded[-1][1:] == ("tailored", None)


def test_duplicates_and_applied_never_reach_browser_or_model() -> None:  # S11-02
    fakes = _Fakes([posting("seen-before"), posting("applied")])
    report = asyncio.run(run_pipeline(fakes.ports(), max_requests=3, backoff=0.0))
    assert (fakes.urls, fakes.extracted, report.model_calls, report.stopped) == ([], [], 0, "no_postings")


def test_not_ready_stops_before_search() -> None:  # FRF-02
    fakes = _Fakes(_fixture())
    ports = replace(fakes.ports(), ready=lambda: "run:no_candidate")
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert (report.stopped, report.jobspy_requests, fakes.queries, fakes.recorded) == ("error", 0, [], [])
    assert "run:no_candidate" in report.error and "job_automation profile" in report.next_step


def test_error_keeps_exception_message() -> None:  # FRF-03
    fakes = _Fakes([posting("good")])

    async def tailor(job: Job) -> dict[str, str]:
        raise TailoringError("tailoring:missing_inputs")

    report = asyncio.run(run_pipeline(replace(fakes.ports(), tailor=tailor), max_requests=3, backoff=0.0))
    assert report.error == "TailoringError: tailoring:missing_inputs"


def test_extraction_code_and_raw_answer_are_saved() -> None:  # FRF-04
    fakes = _Fakes([posting("bad-extraction", FULL + "bad-extraction")])
    report = asyncio.run(run_pipeline(fakes.ports(), max_requests=3, backoff=0.0))
    outcome = report.postings[0]
    assert (outcome.reason, outcome.detail) == ("extraction_invalid", "schema")
    assert fakes.files[(outcome.key, "extract_raw.txt")] == "{not json"


def test_tailoring_job_keeps_pre_ticket_requirement_shape() -> None:  # SCE-01
    from job_automation.jobs.pipeline import _tailoring_job

    model = JobModel(
        countries=("US",), sponsorship="not_offered", degree="bachelor degree", min_years=5,
        required_skills=(SkillReq(name="Python"),), preferred_skills=("Go",),
    )
    snapshot = _tailoring_job(posting("a"), FULL or "text", model).requirements
    assert snapshot is not None
    reqs = snapshot.requirements
    assert reqs.administrative == () and reqs.experience == ()
    assert [(g.importance, g.terms[0].name) for g in reqs.professional] == [("required", "Python"), ("preferred", "Go")]
    assert reqs.coverage == "requirements_found"


def test_model_requirements_derives_administrative() -> None:  # SCE-01
    from job_automation.jobs.pipeline import JobModel, model_requirements

    empty = model_requirements(JobModel())
    assert empty.administrative == () and empty.coverage == "none_stated"
    reqs = model_requirements(JobModel(countries=("ca",), sponsorship="not_offered", clearance_required=True))
    assert [(a.kind, a.country_code) for a in reqs.administrative] == [
        ("work_authorization", "CA"), ("sponsorship", "CA"), ("license", None)
    ]
    assert reqs.coverage == "requirements_found"
    offered = model_requirements(JobModel(countries=("US",), sponsorship="offered"))
    assert [a.kind for a in offered.administrative] == ["work_authorization"]


def test_model_requirements_derives_degree_from_degree_field() -> None:  # SCE-01
    from job_automation.jobs.pipeline import JobModel, model_requirements

    reqs = model_requirements(JobModel(degree="bachelor degree", requirements=("Knows Python",)))
    assert [(a.kind, a.value, a.importance) for a in reqs.administrative] == [
        ("degree", "bachelor degree", "required")
    ]


def test_model_requirements_derives_no_degree_when_none() -> None:  # SCE-01
    from job_automation.jobs.pipeline import JobModel, model_requirements

    assert model_requirements(JobModel(requirements=("A degree is nice",))).administrative == ()


def test_model_requirements_maps_years() -> None:  # SCE-01
    from decimal import Decimal

    from job_automation.jobs.pipeline import JobModel, SkillReq, model_requirements

    reqs = model_requirements(JobModel(min_years=5, required_skills=(SkillReq(name="Java", min_years=3),)))
    assert [t.minimum_years for g in reqs.professional for t in g.terms] == [Decimal("3.0")]
    experience = [(e.kind, e.minimum_years, e.importance) for e in reqs.experience]
    assert experience == [("general", Decimal("5.0"), "required")]
    assert reqs.coverage == "requirements_found"



def _with_form(fakes: _Fakes, outcome: FormOutcome | Exception) -> tuple[PipelinePorts, list[str]]:
    keys: list[str] = []

    async def form(job: Job, key: str) -> FormOutcome:
        keys.append(key)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return replace(fakes.ports(), form=form), keys


@pytest.mark.parametrize("status", ["applied", "parked"])
def test_form_outcome_recorded_after_form(status: FormStatus) -> None:  # E2E-01
    fakes = _Fakes([posting("good")])
    ports, keys = _with_form(fakes, FormOutcome(status, ("captcha_timeout",) if status == "parked" else ()))
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert (report.stopped, report.form_status, report.last_step) == ("after_form", status, "form")
    assert report.form_reasons == (("captcha_timeout",) if status == "parked" else ())
    assert fakes.recorded[-1][1:] == ("tailored", None) and keys == [report.postings[0].key]
    assert fakes.files[("", "report.json")]["form_status"] == status
    assert report.next_step and "{" not in report.next_step


def test_form_cancelled_not_recorded() -> None:  # E2E-01
    fakes = _Fakes([posting("good")])
    ports, _ = _with_form(fakes, FormOutcome("cancelled"))
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert (report.stopped, report.form_status, fakes.recorded) == ("after_form", "cancelled", [])
    assert "nothing was submitted" in report.next_step


@pytest.mark.parametrize("error", [FormError("form:browser:Error"), LLMError("unreachable")])
def test_form_error_stops_unrecorded(error: Exception) -> None:  # E2E-02
    fakes = _Fakes([posting("good")])
    ports, _ = _with_form(fakes, error)
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert (report.stopped, report.last_step, fakes.recorded) == ("error", "form", [])
    assert type(error).__name__ in report.error


def test_no_form_port_keeps_after_tailoring() -> None:  # E2E-01
    fakes = _Fakes([posting("good")])
    report = asyncio.run(run_pipeline(fakes.ports(), max_requests=3, backoff=0.0))
    assert (report.stopped, report.form_status, report.form_reasons) == ("after_tailoring", "not_run", ())


def _ranked(owned: int) -> str:
    return FULL + f"cov={owned}"


class _Ranked(_Fakes):
    """Eight required skills; the posting text says how many of them the candidate owns."""

    async def extract(self, chunks: JobChunks) -> JobModel:
        self.extracted.append(chunks.requirements)
        owned = int(chunks.requirements.rsplit("cov=", 1)[1])
        names = [f"own{i}" if i < owned else f"lack{i}" for i in range(8)]
        return JobModel(countries=("CA",), required_skills=tuple(SkillReq(name=n) for n in names))

    def ports(self) -> PipelinePorts:
        return replace(super().ports(), evidence=lambda: ((lambda q: q.name.startswith("own")), (_Auth("CA"),)))


def test_bp01_tailors_highest_coverage_in_batch() -> None:  # BP-01
    fakes = _Ranked([posting("a", _ranked(5)), posting("b", _ranked(3)), posting("c", _ranked(7))])
    cache = _DictCache()
    for c in (5, 3, 7):
        owned = [f"own{i}" if i < c else f"lack{i}" for i in range(8)]
        model = JobModel(countries=("CA",), required_skills=tuple(SkillReq(name=x) for x in owned))
        cache.put(hashlib.sha256(_ranked(c).encode()).hexdigest(), "v1", model)
    ports = replace(fakes.ports(), cache=cache, prompt_version="v1")
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert fakes.extracted == [] and report.model_calls == 1
    by_key = {o.key: o for o in report.postings}
    keys = [hashlib.sha256(posting_key(posting(n)).encode()).hexdigest()[:12] for n in "abc"]
    assert fakes.tailored[0].posting.company == "Example c" and len(fakes.tailored) == 1
    a, b, c_out = (by_key[k] for k in keys)
    assert (a.reason, a.coverage) == ("outranked", 0.625)
    assert (b.reason, c_out.reason, c_out.last_step) == ("skills_below_60", None, "tailored")
    assert report.stopped == "after_tailoring"
    assert [r[1] for r in fakes.recorded] == ["skipped", "tailored"]  # the outranked posting is not persisted


def test_bp01_ties_keep_batch_order() -> None:  # BP-01
    pairs = (("a", 3), ("b", 6), ("c", 4), ("d", 6))
    fakes = _Ranked([posting(n, _ranked(c)) for n, c in pairs])
    report = asyncio.run(run_pipeline(fakes.ports(), max_requests=3, backoff=0.0))
    assert fakes.tailored[0].posting.company == "Example b"
    assert [o.reason for o in report.postings].count("outranked") == 1
    assert report.postings[-1].reason == "outranked" and report.postings[-1].coverage == 0.75


def test_bp01_extraction_calls_at_most_one_per_posting() -> None:  # BP-01
    fakes = _Ranked([posting(n, _ranked(c)) for n, c in (("a", 7), ("b", 2), ("c", 6), ("d", 1))])
    report = asyncio.run(run_pipeline(fakes.ports(), max_requests=3, backoff=0.0))
    assert (len(fakes.extracted), len(fakes.tailored), report.model_calls) == (4, 1, 5)


def test_bp01_no_passing_match_pages_next() -> None:  # BP-01
    page_one = [posting(f"w{i}", _ranked(3)) for i in range(10)]
    fakes = _Ranked([*page_one, posting("z", _ranked(6))])
    report = asyncio.run(run_pipeline(fakes.ports(), max_requests=3, backoff=0.0))
    assert [job.posting.company for job in fakes.tailored] == ["Example z"]
    assert (report.jobspy_requests, report.stopped) == (2, "after_tailoring")


class _DictCache:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], JobModel] = {}

    def get(self, jd_sha256: str, prompt_version: str) -> JobModel | None:
        return self.store.get((jd_sha256, prompt_version))

    def put(self, jd_sha256: str, prompt_version: str, model: JobModel) -> None:
        self.store[(jd_sha256, prompt_version)] = model


def test_bp01_outranked_reranked_next_run_from_cache() -> None:  # BP-01
    fakes = _Ranked([posting("hi", _ranked(7)), posting("lo", _ranked(5))])
    ports = replace(fakes.ports(), cache=_DictCache(), prompt_version="v1")
    first = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert [job.posting.company for job in fakes.tailored] == ["Example hi"]
    assert first.stopped == "after_tailoring"
    fakes.applied_names.add("hi")
    fakes.extracted.clear()
    fakes.tailored.clear()
    second = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert [job.posting.company for job in fakes.tailored] == ["Example lo"]
    assert (fakes.extracted, second.model_calls) == ([], 1)
