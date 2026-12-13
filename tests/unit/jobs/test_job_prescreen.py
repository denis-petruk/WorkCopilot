"""Deterministic pre-screen and posting-fact injection (JE-03, JE-06)."""

from __future__ import annotations

from job_automation.jobs.application.pipeline import PrescreenProfile, prescreen, with_posting_facts
from job_automation.jobs.domain.models import JobModel, JobPostingFacts
from job_automation.jobs.ports import JobChunks

SKILLS = ("Python", "Go", "Rust", "Kafka", "Docker", "Java", "Ruby", "Scala")


def chunks(required: tuple[str, ...], *, extra: str = "", preferred: str = "") -> JobChunks:
    text = "Requirements\n" + "\n".join(f"- {name}" for name in required)
    return JobChunks(requirements=text + extra, keywords=", ".join(SKILLS), unlabeled=preferred)


def profile(*owned: str, clearance: bool = False, citizen: bool = False) -> PrescreenProfile:
    return PrescreenProfile(frozenset(s.casefold() for s in owned), clearance, citizen)


def test_prescreen_clearance() -> None:
    cue = chunks(("Python",), extra="\n- Active TS/SCI security clearance required")
    assert prescreen(cue, profile("Python")) == "hard_clearance"
    assert prescreen(cue, profile("Python", clearance=True)) is None
    assert prescreen(chunks(("Python",), extra="\n- No clearance required"), profile("Python")) is None
    citizen = chunks(("Python",), extra="\n- Must be a US citizen")
    assert prescreen(citizen, profile("Python")) == "hard_clearance"
    assert prescreen(citizen, profile("Python", citizen=True)) is None


def test_prescreen_catalog() -> None:
    five = chunks(SKILLS[:5])
    assert prescreen(five, profile("Python")) == "skills_below_60"


def test_prescreen_boundary() -> None:
    five = chunks(SKILLS[:5])
    assert prescreen(five, profile("Python", "Go", "Rust")) is None
    assert prescreen(JobChunks(keywords="Python, Go"), profile()) is None
    assert prescreen(chunks(()), profile()) is None


def test_prescreen_preferred_heavy() -> None:
    heavy = chunks(SKILLS[:5], extra="\nNice to have: Java, Ruby, Scala", preferred="Bonus: Java Ruby Scala")
    assert prescreen(heavy, profile("Python", "Go", "Rust")) is None


def test_with_posting_facts() -> None:
    facts = JobPostingFacts(title="Dev", company="Acme", remote_country_codes=())
    out = with_posting_facts(JobModel(), facts)
    assert (out.title, out.company) == ("Dev", "Acme")


def test_prescreen_cue_is_narrow() -> None:
    for line in ("We handle customs clearance", "Our corporate citizenship program", "We serve citizens daily"):
        assert prescreen(chunks(("Python",), extra=f"\n- {line}"), profile("Python")) is None


def test_prescreen_headingless_passes() -> None:
    headless = JobChunks(requirements="- Python\n- Go\n- Rust\n- Kafka\n- Docker", keywords=", ".join(SKILLS))
    assert prescreen(headless, profile()) is None
