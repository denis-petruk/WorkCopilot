"""What counts as a required skill, and which held skills answer it. Invented postings."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from job_automation.candidate.domain.models import Candidate
from job_automation.entrypoints import bootstrap
from job_automation.infrastructure.llm.job_inference import chunk_jd
from job_automation.jobs.application.pipeline import PrescreenProfile, prescreen, with_posting_facts
from job_automation.jobs.domain.models import JobLocation, JobModel, JobPostingFacts, SkillReq
from job_automation.jobs.domain.policies import Qualification, match_job
from job_automation.skills.domain.models import CandidateSkill, SkillCatalog
from job_automation.skills.domain.resolver import expand_terms, resolve_skill_qualification, skill_kin
from job_automation.skills.domain.seed import build_seed_catalog, offer_catalog


def _candidate(*skills: str) -> Candidate:
    return Candidate(
        candidate_id="c",
        skills=[CandidateSkill(candidate_skill_id=f"s{n}", name=name) for n, name in enumerate(skills)],
    )


def _offered(asked: str, *held: str) -> bool:
    catalog = offer_catalog(build_seed_catalog())
    found = resolve_skill_qualification(_candidate(*held), catalog, asked, reference_date=date(2026, 1, 1))
    return found.status.startswith("confirmed")


@pytest.mark.parametrize(
    ("asked", "held"),
    [
        ("Machine Learning", "PyTorch"), ("ML", "scikit-learn"), ("Artificial Intelligence", "LSTM"),
        ("GitHub", "GitHub Actions"), ("LLMs", "LangChain"), ("AI agent", "LangGraph"),
        ("Model Context Protocol (MCP)", "MCP"), ("Tool Calling", "function calling"),
        ("Structured Outputs (JSON Schema)", "structured outputs"), ("Cloud platforms", "Azure"),
        ("Strong coding skills in any programming language", "Python"),
    ],
)  # fmt: skip
def test_a_held_skill_answers_the_general_one_it_is_an_instance_of(asked: str, held: str) -> None:
    assert _offered(asked, held)


@pytest.mark.parametrize(
    ("asked", "held"),
    [("PyTorch", "Machine Learning"), ("Java", "Python"), ("LangGraph", "AI Agents"), ("AWS", "Cloud platforms"),
     ("GitHub Actions", "GitHub"), ("Snowpark (Python)", "Python")],
)  # fmt: skip
def test_the_general_skill_never_answers_the_specific_one(asked: str, held: str) -> None:
    assert not _offered(asked, held)


def test_what_is_offered_never_widens_what_may_be_claimed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The truth check and tailoring read the stored catalog through these two callbacks."""
    stored = build_seed_catalog()

    class _Repository:
        def __init__(self, _: object) -> None: ...

        def load_catalog(self) -> SkillCatalog:
            return stored

    monkeypatch.setattr(bootstrap, "SQLiteSkillRepository", _Repository)
    for specific, general in (("PyTorch", "Machine Learning"), ("GitHub Actions", "GitHub"), ("LangGraph", "LLMs")):
        kin = bootstrap._term_kin(tmp_path)([specific, general])  # type: ignore[arg-type]  # repository is faked
        assert general.casefold() not in kin[specific.casefold()]
        assert specific.casefold() not in kin[general.casefold()]
        owned = _candidate(specific)
        assert bootstrap._term_expander(tmp_path)(owned, [general]) == (general,)  # type: ignore[arg-type]
    assert stored == build_seed_catalog()  # offering builds a copy

    class _Held:
        def get_active_candidate(self) -> tuple[Candidate, None]:
            return _candidate("PyTorch"), None

    class _Skills:
        def catalog(self) -> SkillCatalog:
            return stored

    supported, _ = bootstrap._candidate_evidence(_Held(), _Skills(), lambda: datetime(2026, 1, 1))()  # type: ignore[arg-type]
    assert supported(Qualification("skill", "Machine Learning", "required"))  # the same profile is offered it
    assert skill_kin(stored, ["PyTorch"]) == skill_kin(build_seed_catalog(), ["PyTorch"])
    assert expand_terms(offer_catalog(stored), ["Machine Learning"], ["PyTorch"]) != ("Machine Learning",)


def _model(*names: str, lines: tuple[str, ...] = ()) -> JobModel:
    return JobModel(required_skills=tuple(SkillReq(name=name) for name in names), requirements=lines)


def _holds(*names: str) -> tuple[object, tuple[()]]:
    def supported(item: Qualification) -> bool:
        return item.name in names

    return supported, ()


def test_spellings_count_once_and_ways_of_working_not_at_all() -> None:
    model = _model(
        "Python", "AI Agents", "AI agent", "Code Review", "code reviews", "human in the loop", "design",
        "data pipeline", "Data Pipelines",
    )  # fmt: skip
    result = match_job(model, _holds("Python", "AI Agents"))  # type: ignore[arg-type]  # evidence stub
    assert [m.label for m in result.matched] == ["Python", "AI Agents"]
    assert [m.label for m in result.missing] == ["data pipeline"]


def test_a_line_offering_alternatives_counts_once_across_spellings() -> None:
    model = _model("ML", "Machine Learning", "Statistics", lines=("Degree work in ML or Statistics",))
    result = match_job(model, _holds("ML"))  # type: ignore[arg-type]  # evidence stub
    assert result.coverage == 1.0 and len(result.matched) == 1


def test_company_text_about_its_hiring_names_no_skill() -> None:
    posting = (
        "Requirements\n- Python\n"
        "We use artificial intelligence tools to support parts of our recruiting process.\n"
        "Our Talent Acquisition team can help with questions.\n"
    )
    chunks = chunk_jd(posting, ("Python", "Artificial Intelligence", "Recruiting", "talent acquisition"))
    assert chunks.keywords == "Python" and "recruiting" not in chunks.requirements
    recruiter = chunk_jd("Requirements\n- 3 years of technical recruiting\n", ("technical recruiting",))
    assert recruiter.keywords == "technical recruiting"


@pytest.mark.parametrize(
    ("listed", "reason"),
    [
        (("Python", "Go"), None),  # half held: the model reads it
        (("Go", "Rust"), None),  # two names are too thin to judge
        (("Python", "Go", "Rust"), None),  # a third
        (("Python", "Go", "Rust", "Kafka"), "skills_below_60"),
    ],
)
def test_the_prescreen_drops_only_a_clear_mismatch(listed: tuple[str, ...], reason: str | None) -> None:
    text = "Requirements\n" + "".join(f"- Production {name}\n" for name in listed)
    profile = PrescreenProfile(frozenset({"Python"}), False, False)
    assert prescreen(chunk_jd(text, listed), profile) == reason


@pytest.mark.parametrize(
    ("board", "text", "countries"),
    [
        ("CA", "Office in Toronto", ("US", "CA")),
        (None, "Canada | Remote - Anticipated Base Salary Range", ("US", "CA")),
        (None, "For roles based in Canada, we cannot hire in Quebec.", ("US",)),
    ],
)
def test_a_country_the_posting_states_is_not_lost_to_the_model(
    board: str | None, text: str, countries: tuple[str, ...]
) -> None:
    facts = JobPostingFacts(
        title="Developer", company="Saltmarsh Goods", work_mode="remote", remote_country_codes=(),
        location=JobLocation(country_code=board) if board else None,
    )  # fmt: skip
    assert with_posting_facts(_model().model_copy(update={"countries": ("US",)}), facts, text).countries == countries
