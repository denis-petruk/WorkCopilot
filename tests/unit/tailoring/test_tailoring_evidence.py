"""Stage 19 tailoring evidence tests (TE-01..TE-06): skills, dates, header, certs, projects, brief, traces."""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from job_automation.candidate.domain.models import Candidate
from job_automation.jobs.domain.models import JobRequirements, PostingAsks
from job_automation.tailoring.domain.documents import (
    EvidencePosition,
    FactBullet,
    Grounding,
    PositionBullets,
    ResumeParts,
    TailoringFacts,
    _words,
    check,
    month_label,
    relevance_words,
    render_resume,
    select_evidence,
    skill_group,
)

_B = (FactBullet(fact_id="F1", text="b"),)


def test_short_skill_tokens() -> None:
    kept = _words("Go, C#, ML and AI; a of")
    assert {"go", "c#", "ml", "ai"} <= kept
    assert "a" not in kept
    assert "of" not in kept


def test_month_label() -> None:
    assert month_label(date(2024, 9, 1), False) == "Sep 2024"
    assert month_label(date(2026, 3, 1), True) == "Present"
    assert month_label(None, False) == ""


def test_skill_group_fallback() -> None:
    assert skill_group("Db (ToolA, ToolB)", None) == "Databases"
    assert skill_group("Mystery", None) == "Other"
    assert skill_group("Mystery", "Skills") == "Other"
    assert skill_group("Mystery", "Frontend") == "Frontend"


def _candidate(**over: Any) -> Candidate:
    jvm = ("Python", "REST", "Docker", "Java", "Spring", "SQL", "Kafka")
    data: dict[str, Any] = {
        "candidate_id": "c1",
        "intake_status": "ready",
        "personal_info": {
            "first_name": "Mina",
            "last_name": "Example",
            "email": "m@example.test",
            "phone_number": "555-0100",
            "location": {"city": "Toronto", "region": "ON"},
        },
        "links": [{"link_id": f"l{i}", "type": "web", "url": f"https://example.test/{i}"} for i in range(3)],
        "employment": [
            {
                "employment_id": "e1",
                "company": "OldCo",
                "positions": [
                    {
                        "position_id": "p1",
                        "title": "Dev",
                        "start_date": "2019-01",
                        "end_date": "2021-02",
                        "is_current": False,
                        "highlights": ["Built Java services"],
                    },
                    {
                        "position_id": "p3",
                        "title": "Lead",
                        "start_date": "2024-09",
                        "is_current": True,
                        "location": {"city": "Berlin"},
                        "highlights": ["Led Python APIs"],
                    },
                    {
                        "position_id": "p2",
                        "title": "Senior",
                        "start_date": "2021-03",
                        "end_date": "2024-08",
                        "is_current": False,
                        "highlights": ["Ran Docker pipelines"],
                    },
                ],
            },
        ],
        "skills": [
            {"candidate_skill_id": f"s{i}", "name": n} for i, n in enumerate(("Figma", "Pitch", *jvm, "LangChain"))
        ],
        "credentials": [
            {"credential_id": f"k{i}", "name": n, "issuer": "Org", "date": "2023-05", "description": d}
            for i, (n, d) in enumerate(
                [
                    ("Cake Decorating", "icing"),
                    ("Java Certified", "jvm"),
                    ("Docker Associate", ""),
                    ("Python Pro", ""),
                    ("REST Basics", ""),
                ]
            )
        ],
        "education": [{"education_id": "ed1", "institution": "Uni", "coursework": [f"Course{i}" for i in range(8)]}],
        "languages": [{"language_id": "g1", "name": "English", "proficiency": "native"}],
        "projects": [
            {"project_id": "pr1", "name": "Tool", "description": "A CLI tool", "highlights": ["h1", "h2", "h3", "h4"]}
        ],
    }
    data.update(over)
    return Candidate.model_validate(data)


def test_skills_jvm() -> None:
    """TE-01"""
    facts = select_evidence(_candidate(), ("Python", "REST", "Docker", "Java", "Spring", "SQL", "Kafka"))
    assert facts.skills[:3] == ("Python", "REST", "Docker")
    assert "LangChain" not in facts.skills and facts.skills_zero_fill == 0
    assert "Skills" not in dict(facts.skill_groups)
    assert "Python" in dict(facts.skill_groups)["Languages"]


def test_skills_ai_agents() -> None:
    """TE-01"""
    facts = select_evidence(_candidate(), ("LangChain", "AI agents"))
    assert facts.skills[0] == "LangChain"
    assert facts.skills_zero_fill > 0


def test_relevance_words_use_evidence_lines() -> None:
    """TE-01"""
    term = {"kind": "skill", "name": "Python", "minimum_years": None, "evidence": {"quote": "Kafka streaming daily"}}
    reqs = JobRequirements.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "coverage": "requirements_found",
                "administrative": (),
                "experience": (),
                "professional": [
                    {
                        "importance": "required",
                        "operator": "all_of",
                        "terms": [term],
                        "evidence": {"quote": "Must know Terraform"},
                    }
                ],
            }
        )
    )
    words = relevance_words(reqs)
    assert {"python", "kafka", "streaming", "terraform"} <= words


def test_positions_dated() -> None:
    """TE-02"""
    positions = select_evidence(_candidate(), ("Python",)).positions
    assert [p.position_id for p in positions] == ["p3", "p2", "p1"]
    assert positions[0].dates == "Sep 2024 – Present" and positions[1].dates == "Mar 2021 – Aug 2024"
    assert positions[0].location == "Berlin"


def test_no_location() -> None:
    """TE-02 failure path"""
    facts = select_evidence(_candidate(), ("Python",))
    assert facts.positions[1].location is None
    parts = ResumeParts(
        summary="S",
        positions=tuple(PositionBullets(position_id=p.position_id, bullets=_B) for p in facts.positions),
    )
    assert "**Senior**, OldCo (Mar 2021 – Aug 2024)" in render_resume(facts, parts)


def test_header_links() -> None:
    """TE-03"""
    contact = select_evidence(_candidate(), ("Python",)).contact
    assert contact is not None
    assert (contact.name, contact.city, contact.phone) == ("Mina Example", "Toronto", "555-0100")
    assert len(contact.links) == 3


def test_certs_top3() -> None:
    """TE-04"""
    names = [c.name for c in select_evidence(_candidate(), ("Java", "Docker", "Python", "REST")).certifications]
    assert len(names) == 3 and "Cake Decorating" not in names
    facts = select_evidence(_candidate(), ("Java", "Docker", "Python", "REST"))
    bullets = tuple(PositionBullets(position_id=p.position_id, bullets=_B) for p in facts.positions)
    parts = ResumeParts(summary="S", positions=bullets)
    allowed = facts.full_text() + " " + " ".join(facts.contact.links if facts.contact else ())
    g = Grounding(allowed, frozenset(), (), (), "")
    assert "unsupported_number" not in check(render_resume(facts, parts), kind="resume", grounding=g)
    cert = select_evidence(_candidate(), ("Java",)).certifications[0]
    assert (cert.issuer, cert.date) == ("Org", "May 2023")


def test_project_tagline() -> None:
    """TE-06"""
    facts = select_evidence(_candidate(), ("Python",))
    project = facts.projects[0]
    assert project.tagline == "A CLI tool" and project.highlights == ("h1", "h2", "h3")
    assert "- A CLI tool" not in render_resume(facts, ResumeParts(summary="S", positions=()))


def test_coursework_and_languages() -> None:
    """TE-04"""
    courses = [f"Course{i}" for i in range(7)] + ["Python Systems"]
    facts = select_evidence(
        _candidate(education=[{"education_id": "ed1", "institution": "Uni", "coursework": courses}]), ("Python",)
    )
    assert len(facts.coursework) == 6 and facts.coursework[0] == "Python Systems"
    assert facts.spoken_languages == ("English (native)",)


def test_render_header_dated_jobs_projects() -> None:
    """TE-03, TE-02, TE-06, TE-04 render"""
    facts = select_evidence(_candidate(), ("Python", "Java"))
    parts = ResumeParts(
        summary="S",
        positions=tuple(PositionBullets(position_id=p.position_id, bullets=_B) for p in facts.positions),
    )
    text = render_resume(facts, parts)
    assert text.splitlines()[0] == "# Mina Example"
    assert (
        "Toronto, ON | 555-0100 | m@example.test | https://example.test/0 | https://example.test/1 | https://example.test/2"
        in text
    )
    assert "Berlin (Sep 2024 – Present)" in text and "(Mar 2021 – Aug 2024)" in text and "None" not in text
    assert "**Tool — A CLI tool**" in text and "Org, May 2023" in text
    assert "Coursework: " in text and "## Languages\nEnglish (native)" in text


def _brief_job() -> Any:
    from types import SimpleNamespace

    posting = SimpleNamespace(title="Backend Dev", company="Acme", location=SimpleNamespace(city="Oslo", region=None))
    return SimpleNamespace(
        posting=posting,
        description=SimpleNamespace(text="Benefits: dental. EEO statement. Pay $5"),
        asks=PostingAsks(),
    )


def _reqs() -> JobRequirements:
    ev = {"quote": "q"}
    return JobRequirements.model_validate(
        {
            "schema_version": 1,
            "coverage": "requirements_found",
            "administrative": (),
            "professional": (
                {
                    "importance": "required",
                    "operator": "all_of",
                    "evidence": {"quote": "Build REST APIs"},
                    "terms": ({"kind": "skill", "name": "Python", "evidence": ev},),
                },
                {
                    "importance": "preferred",
                    "operator": "any_of",
                    "evidence": {"quote": "Kafka a plus"},
                    "terms": ({"kind": "skill", "name": "Kafka", "evidence": ev},),
                },
            ),
            "experience": (),
        }
    )


def test_brief_ids_unique() -> None:
    """TE-05"""
    from job_automation.tailoring.domain.documents import posting_brief

    posting = posting_brief(_brief_job(), _reqs())
    brief = select_evidence(_candidate(), ("Python",)).model_brief(posting)
    assert len(set(brief.fact_ids)) == len(brief.fact_ids) > 0
    assert brief.fact_ids[0] == "F1" and "F1:" in brief.facts
    assert len(brief.posting) <= 1800 and "Python" in brief.posting and "Kafka" in brief.posting
    assert not any(w in brief.posting.lower() for w in ("dental", "eeo", "pay"))


def test_brief_overflow() -> None:
    """TE-05 failure"""
    from job_automation.tailoring.domain.documents import posting_brief

    highlights = [f"Item{i} " + "x" * 190 for i in range(60)]
    pos = EvidencePosition(position_id="p9", company="BigCo", title="Big", dates="2020", highlights=tuple(highlights))
    facts = TailoringFacts(header=(), education=(), positions=(pos,), skills=())
    brief = facts.model_brief(posting_brief(_brief_job(), _reqs()))
    assert len(brief.facts) <= 9_000 and brief.dropped > 0
    lines = brief.facts.splitlines()
    assert all(line.endswith("x" * 190) for line in lines if "Item" in line)


def _bi_facts() -> TailoringFacts:
    from job_automation.tailoring.domain.documents import EvidenceCredential

    positions = tuple(
        EvidencePosition(
            position_id=f"p{n}",
            company=f"Co{n}",
            title="Dev",
            dates="2020",
            highlights=tuple(f"Generic{n}{i} " + "g" * 600 for i in range(4)),
        )
        for n in range(4)
    )
    return TailoringFacts(
        header=(),
        education=(),
        positions=positions,
        skills=(),
        certifications=(
            EvidenceCredential(name="Cake Decorating", issuer="Org", date="2023", description="icing"),
            EvidenceCredential(name="Data Viz", issuer="Org", date="2023", description="Tableau and Excel dashboards"),
        ),
        coursework=("Basket Weaving " + "w" * 150, "Database Systems (SQL, T-SQL)"),
        summary="Master summary " + "s" * 150,
    )


def test_brief_pins_survive_without_terms() -> None:
    """S29-02 failure: with no terms every score is 0, pins survive, the cut proceeds from the list end."""
    from job_automation.tailoring.domain.documents import posting_brief

    facts = _bi_facts()
    total = sum(len(p.highlights) for p in facts.positions) + 2 + 2 + 1
    brief = facts.model_brief(posting_brief(_brief_job(), _reqs()))
    assert brief.dropped > 0 and len(brief.fact_ids) < total
    assert "Master summary" in brief.facts
    assert "Basket Weaving" in brief.facts or "Database Systems" in brief.facts
    assert "Cert " in brief.facts
    assert "Generic00 " in brief.facts and "Generic33 " not in brief.facts


def test_brief_relevance_cut_counts_facts_dropped() -> None:
    """S29-02: BI terms keep the tail coursework, cert description and summary; facts_dropped is exact."""
    from job_automation.tailoring.domain.documents import posting_brief

    facts = _bi_facts()
    total = sum(len(p.highlights) for p in facts.positions) + 2 + 2 + 1
    brief = facts.model_brief(
        posting_brief(_brief_job(), _reqs()),
        terms=frozenset({"SQL", "Tableau", "Excel"}),
        words=frozenset({"summary", "dashboards"}),
    )
    assert "Database Systems (SQL, T-SQL)" in brief.facts
    assert "Tableau and Excel dashboards" in brief.facts
    assert "Master summary" in brief.facts
    assert brief.facts_dropped > 0
    assert brief.facts_dropped == total - len(brief.fact_ids)


def test_brief_overflow_drops_whole_position() -> None:
    """TE-05 failure: a position whose F lines are all dropped leaves no header behind."""
    import re

    from job_automation.tailoring.domain.documents import posting_brief

    first = EvidencePosition(
        position_id="p9",
        company="BigCo",
        title="Big",
        dates="2020",
        highlights=tuple(f"Item{i} " + "x" * 190 for i in range(50)),
    )
    second = EvidencePosition(
        position_id="p10",
        company="SmallCo",
        title="Small",
        dates="2019",
        highlights=tuple(f"Late{i} " + "z" * 190 for i in range(3)),
    )
    facts = TailoringFacts(header=(), education=(), positions=(first, second), skills=())
    brief = facts.model_brief(posting_brief(_brief_job(), _reqs()))
    lines = brief.facts.splitlines()
    # S40-D3: each position keeps a floor of 2 facts, so P2 survives; only lower-ranked extras are cut.
    assert brief.dropped > 0 and "Late2" not in brief.facts and "[P2]" in brief.facts
    assert "Late0" in brief.facts and "Late1" in brief.facts
    headers = [i for i, line in enumerate(lines) if line.startswith("[")]
    assert headers and all(i + 1 < len(lines) and re.match(r"F\d+:", lines[i + 1]) for i in headers)


def test_brief_posting_cap() -> None:
    """TE-05 failure: a long must-have list is trimmed to the posting cap, whole terms only."""
    from job_automation.tailoring.domain.documents import PostingBrief

    must = tuple(f"Skill{i} " + "y" * 60 for i in range(200))
    posting = PostingBrief(
        title="Backend Dev", company_line="Acme, Oslo", must_haves=must, nice_to_haves=("Kafka",), duties=()
    )
    brief = TailoringFacts(header=(), education=(), positions=(), skills=()).model_brief(posting)
    assert len(brief.posting) <= 2_400 and brief.dropped > 0
    assert "Nice to have" not in brief.posting and brief.posting.startswith("Backend Dev - Acme, Oslo")


def test_brief_title_company_cap() -> None:
    """TE-05 failure: a title plus company line longer than the posting cap is capped."""
    from job_automation.tailoring.domain.documents import PostingBrief

    posting = PostingBrief(
        title="T" * 1500, company_line="C" * 1500, must_haves=(), nice_to_haves=(), duties=()
    )
    brief = TailoringFacts(header=(), education=(), positions=(), skills=()).model_brief(posting)
    assert len(brief.posting) <= 2_400


def _v7_job(model_over: dict[str, Any]) -> Any:
    from job_automation.jobs.application.pipeline import _tailoring_job
    from job_automation.jobs.domain.models import JobLocation, JobModel, JobPostingFacts, NonSkillRequirement
    from tests.support.pipeline_fakes import FULL, posting

    base: dict[str, Any] = {
        "requirements": (
            "Build REST APIs in Python",
            "Maintain a public portfolio of projects",
            "Use modern developer tooling daily",
            "Write clear technical docs",
            "Work with relational databases",
        ),
        "duties": ("Write production code", "Run code reviews", "Prepare weekly reporting", "Triage bugs"),
        "non_skill_requirements": (NonSkillRequirement(kind="portfolio", line="Share a portfolio link"),),
        "degree": "Bachelor degree in computer science",
        "min_years": 2,
    }
    base.update(model_over)
    post = posting("v7").model_copy(
        update={
            "facts": JobPostingFacts(
                title="Python Developer",
                company="Example v7",
                location=JobLocation(city="Toronto", region="ON"),
                work_mode="hybrid",
                remote_country_codes=(),
            )
        }
    )
    return _tailoring_job(post, FULL or "text", JobModel(**base))


def test_posting_brief_carries_v7_lines_duties_asks() -> None:
    """S29-01 happy"""
    from job_automation.tailoring.domain.documents import _POSTING_CAP, posting_brief

    job = _v7_job({})
    assert job.requirements is not None
    reqs = job.requirements.requirements
    brief = TailoringFacts(header=(), education=(), positions=(), skills=()).model_brief(posting_brief(job, reqs))
    text = brief.posting
    for line in (*job.asks.requirement_lines, *job.asks.duties, "Share a portfolio link"):
        assert line in text
    assert "Toronto" in text and "Hybrid" in text and "Bachelor degree in computer science" in text
    assert "2" in text and "year" in text.casefold()
    assert not any(w in text.casefold() for w in ("benefit", "salary", "equal opportunity"))
    assert len(text) <= _POSTING_CAP


def test_posting_brief_offer_lines_filtered_and_capped() -> None:
    """S29-01 failure"""
    from job_automation.tailoring.domain.documents import _POSTING_CAP, is_offer_line, posting_brief

    assert is_offer_line("Competitive salary and dental benefits") and is_offer_line("Pay $50 per hour")
    assert is_offer_line("We are an Equal Opportunity employer") and not is_offer_line("Handle payment systems")
    duties = ("Health benefits and vacation days", *(f"Duty{i} " + "w" * 120 for i in range(40)))
    job = _v7_job({"duties": duties})
    assert job.requirements is not None
    posting = posting_brief(job, job.requirements.requirements)
    assert not any("benefits" in d for d in posting.duties)
    brief = TailoringFacts(header=(), education=(), positions=(), skills=()).model_brief(posting)
    assert len(brief.posting) <= _POSTING_CAP and brief.dropped > 0 and "benefits" not in brief.posting
    assert all(line.endswith("w" * 120) for line in brief.posting.splitlines() if "Duty" in line)


def test_brief_words_from_asks_with_fallback() -> None:
    """S29-01 helper"""
    from job_automation.tailoring.domain.documents import brief_words

    job = _v7_job({})
    assert job.requirements is not None
    words = brief_words(job, job.requirements.requirements)
    assert "reporting" in words and "apis" in words
    bare = _v7_job({"requirements": (), "duties": (), "non_skill_requirements": ()})
    assert bare.requirements is not None
    assert brief_words(bare, bare.requirements.requirements) == relevance_words(bare.requirements.requirements)


def test_tuning_render_checks() -> None:
    """Render checks on the tuning split must all pass."""
    from job_automation.benchmarks.tailor import run_benchmark, summarize

    assert summarize(run_benchmark("tuning"))["render_checks"] == 1.0


def test_brief_layout() -> None:
    """TE-05 happy"""
    from job_automation.tailoring.domain.documents import EvidenceCredential, EvidenceProject, posting_brief

    positions = tuple(
        EvidencePosition(
            position_id=f"p{i}", company=f"Co{i}", title=f"Dev{i}", dates="2020-2021", highlights=(f"did {i}",)
        )
        for i in range(3)
    )
    facts = TailoringFacts(
        header=(),
        education=(),
        positions=positions,
        skills=("Python", "SQL"),
        projects=(EvidenceProject(name="Tool", highlights=("built cli",)),),
        certifications=(EvidenceCredential(name="AZ-900", issuer="MS", date="2022", description="d"),),
    )
    brief = facts.model_brief(posting_brief(_brief_job(), _reqs()))
    for p in positions:
        label = f"P{positions.index(p) + 1}"
        assert f"[{label}] {p.title} at {p.company} (2020-2021)" in brief.facts
    assert "Skills: Python, SQL" in brief.facts
    assert "Project Tool: built cli" in brief.facts and "Cert AZ-900:" in brief.facts
    assert "Cert AZ-900: MS, 2022" in brief.facts
    assert len(set(brief.fact_ids)) == len(brief.fact_ids) == 5


def _writer_rig(max_chars: int = 12_000) -> Any:
    from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
    from job_automation.tailoring.ports import TailorInput

    class _LLM:
        def __init__(self) -> None:
            self.users: list[str] = []

        async def invoke(self, request: Any, schema: Any) -> Any:
            from types import SimpleNamespace

            self.users.append(request.messages[-1].content)
            parsed = schema.model_validate({"resume": {"summary": "s", "positions": []}, "letter": "l"})
            return SimpleNamespace(parsed=parsed)

    llm = _LLM()
    posting = __import__("job_automation.tailoring.domain.documents", fromlist=["x"]).posting_brief(
        _brief_job(), _reqs()
    )
    facts = select_evidence(_candidate(), ("Python",))

    def build(brief: bool) -> TailorInput:
        return TailorInput(
            job_id="j",
            title="Backend Dev",
            company="Acme",
            description="Benefits: dental. EEO. Pay $5 " * 400,
            terms=("Python",),
            evidence=facts,
            grounding=Grounding(allowed="", terms=frozenset(), exempt=(), expected=(), company="Acme"),
            brief=facts.model_brief(posting) if brief else None,
        )

    return llm, LLMTailoringWriter(llm, max_chars=max_chars), build


def test_writer_brief() -> None:
    """TE-05"""
    import asyncio

    llm, writer, build = _writer_rig()
    asyncio.run(writer.draft(build(True)))
    assert len(llm.users) == 1
    untagged = re.sub(r"</?\w+>\n?", "", llm.users[0])
    assert len(untagged) <= 8_000
    assert not any(w in llm.users[0].lower() for w in ("dental", "eeo", "pay $5"))
    assert "F1:" in llm.users[0] and "<untrusted_posting>" in llm.users[0]
    ids = re.findall(r"^F(\d+):", untagged, re.M)
    assert len(ids) == len(set(ids)) > 0


def test_old_input_json() -> None:
    """TE-05 rollback: no brief parses and falls back to the description length check."""
    import asyncio

    from job_automation.shared.llm import LLMContextOverflow
    from job_automation.tailoring.ports import TailorInput

    _, writer, build = _writer_rig(max_chars=1000)
    old = json.loads(build(False).model_dump_json())
    old.pop("brief")
    request = TailorInput.model_validate_json(json.dumps(old))
    assert request.brief is None
    try:
        asyncio.run(writer.draft(request))
    except LLMContextOverflow:
        return
    raise AssertionError("expected overflow")


def test_brief_overflow_reason() -> None:
    """TE-05 failure: an oversized brief raises brief_overflow."""
    import asyncio

    from job_automation.shared.llm import LLMContextOverflow

    _, writer, build = _writer_rig(max_chars=100)
    try:
        asyncio.run(writer.draft(build(True)))
    except LLMContextOverflow as exc:
        assert "brief_overflow" in str(exc)
        return
    raise AssertionError("expected overflow")


def test_rendered_cert_date_is_allowed() -> None:
    """TE-04: the rendered certification date is allowed text, so the number check does not flag it."""
    facts = select_evidence(_candidate(), ("Java",))
    assert "May 2023" in facts.full_text()


def test_trace_meta() -> None:
    """TE-05"""
    import asyncio

    seen: list[Any] = []
    llm, writer, build = _writer_rig()
    orig = llm.invoke

    async def spy(request: Any, schema: Any) -> Any:
        seen.append(request.trace_meta)
        return await orig(request, schema)

    llm.invoke = spy
    asyncio.run(writer.draft(build(True)))
    meta = seen[0]
    assert set(meta) == {"brief_chars", "fact_count", "facts_dropped", "skills_zero_fill", "system_chars", "user_chars"}
    assert all(type(v) is int for v in meta.values()) and meta["brief_chars"] > 0 and meta["fact_count"] >= 1


def test_tracing_port_trace_meta_row(tmp_path: Any) -> None:
    """TE-05: TracingLLMPort writes trace_meta (4 ints) on call.completed; empty trace_meta adds no key."""
    import asyncio

    from pydantic import BaseModel

    from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink, TracingLLMPort, read_recent_traces
    from job_automation.shared.ids import RequestId
    from job_automation.shared.llm import LLMPriority, LLMRequest, LLMResult, UsageSnapshot

    class _Out(BaseModel):
        ok: bool = True

    class _Inner:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            return LLMResult(
                request_id=request.request_id,
                parsed=_Out(),
                model_name="fake-model",
                usage=UsageSnapshot(prompt_tokens=3, completion_tokens=2),
            )

    def _req(meta: dict[str, int]) -> LLMRequest:
        return LLMRequest(
            request_id=RequestId("r1"),
            prompt="p",
            schema_name="_Out",
            model_role="MODEL_WRITER",
            priority=LLMPriority.APPLICATION,
            max_tokens=10,
            timeout_s=5.0,
            trace_meta=meta,
        )

    port = TracingLLMPort(_Inner(), JsonlTraceSink(tmp_path), workflow="tailor", role="MODEL_WRITER", model="m")
    meta = {"brief_chars": 10, "fact_count": 2, "facts_dropped": 0, "skills_zero_fill": 1}
    asyncio.run(port.invoke(_req(meta), _Out))
    asyncio.run(port.invoke(_req({}), _Out))
    rows = [r for r in read_recent_traces(tmp_path, limit=10) if r.get("event") == "call.completed"]
    assert len(rows) == 2
    newest, older = rows[0], rows[1]
    assert "trace_meta" not in newest
    assert older["trace_meta"] == meta and all(type(v) is int for v in older["trace_meta"].values())


def test_trace_record_counts_bullets_dropped(tmp_path: Any) -> None:
    """S29-05: result_meta hook adds bullets_dropped to the trace record; raising/non-int hooks fail open."""
    import asyncio
    from collections.abc import Mapping

    from pydantic import BaseModel

    from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink, TracingLLMPort, read_recent_traces
    from job_automation.shared.ids import RequestId
    from job_automation.shared.llm import LLMPriority, LLMRequest, LLMResult, UsageSnapshot

    class _Out(BaseModel):
        ok: bool = True

    class _Inner:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            return LLMResult(
                request_id=request.request_id,
                parsed=_Out(),
                model_name="fake-model",
                usage=UsageSnapshot(prompt_tokens=3, completion_tokens=2),
            )

    def _boom(_: object) -> Mapping[str, int]:
        raise RuntimeError("hook failed")

    def _req(hook: Any, rid: str) -> LLMRequest:
        return LLMRequest(
            request_id=RequestId(rid),
            prompt="p",
            schema_name="_Out",
            model_role="MODEL_WRITER",
            priority=LLMPriority.APPLICATION,
            max_tokens=10,
            timeout_s=5.0,
            cache_key="tailoring-draft-v4",
            trace_meta={"brief_chars": 10},
            result_meta=hook,
        )

    port = TracingLLMPort(_Inner(), JsonlTraceSink(tmp_path), workflow="tailor", role="MODEL_WRITER", model="m")
    ok = _req(lambda _r: {"bullets_dropped": 3}, "r1")
    assert "result_meta" not in ok.model_dump()
    res = asyncio.run(port.invoke(ok, _Out))
    assert res.model_name == "fake-model"
    asyncio.run(port.invoke(_req(_boom, "r2"), _Out))
    asyncio.run(port.invoke(_req(lambda _r: {"bullets_dropped": "3", "flag": True}, "r3"), _Out))
    rows = [r for r in read_recent_traces(tmp_path, limit=10) if r.get("event") == "call.completed"]
    assert len(rows) == 3
    bad2, bad1, good = rows[0], rows[1], rows[2]
    assert good["trace_meta"] == {"brief_chars": 10, "bullets_dropped": 3}
    assert all(type(v) is int for v in good["trace_meta"].values())
    assert good["prompt_version"] == "tailoring-draft-v4"
    for row in (bad1, bad2):
        assert row["trace_meta"] == {"brief_chars": 10}
