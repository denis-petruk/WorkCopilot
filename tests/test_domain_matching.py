# ruff: noqa
"""Moved verbatim from tests/test_pipeline.py (phase 31); shared preamble injected."""

from support import pipeline_preamble as _pipeline

globals().update({name: value for name, value in vars(_pipeline).items() if not name.startswith("__")})

@pytest.mark.parametrize(
    ("candidate_skill", "job_req", "expected_match", "expected_related"),
    [
        ("Python", "Python", True, False),
        ("Machine Learning", "ML", True, False),
        ("RN", "Registered Nurse", True, False),
        ("FP&A", "Financial Planning and Analysis", True, False),
        ("P&L", "Profit and Loss", True, False),
        ("Microsoft Excel", "Excel", True, False),
        ("Preventative Maintenance", "Preventive Maintenance", True, False),
        ("Java", "JavaScript", False, False),
        ("SQL", "SQL Server", False, True),
        ("Machine Learning", "Machine Learning Operations", False, True),
        ("Python", "Advanced Python", False, True),
        ("AWS", "AWS Solutions Architect certification", False, False),
    ],
)
def test_skill_matching_and_relatedness(
    candidate_skill: str, job_req: str, expected_match: bool, expected_related: bool
) -> None:
    skill = Skill(name=candidate_skill)
    assert skill.matches(job_req) is expected_match
    assert skill.is_related(job_req) is expected_related


def test_experience_keys_unique_for_repeated_company_and_title() -> None:
    cand = Candidate(
        first_name="Sam",
        last_name="Lee",
        experience=[
            Experience(company="Acme Corp", title="Analyst", start="2023-01", end="2023-12"),
            Experience(company="Acme Corp", title="Analyst", start="2023-01", end="2024-06"),
        ],
    )
    keys = cand.experience_keys()
    assert len(keys) == 2
    assert len(set(keys)) == 2


def test_alternative_certification_one_valid_option_is_sufficient() -> None:
    cand = Candidate(
        first_name="Pat",
        last_name="Chen",
        seniority="Mid",
        location=Location(city="Toronto", province="ON", country_code="CA"),
        experience=[Experience(company="Volt Co", title="Electrician", start="2021-01", end="2025-12")],
        skills=[Skill(name="Industrial Wiring")],
        certifications=[Certification(name="Red Seal")],
    )
    job = Job(
        title="Industrial Electrician",
        company="GridWorks",
        seniority="Mid",
        location=Location(city="Toronto", province="ON", country_code="CA"),
        required_skills=["Industrial Wiring"],
        alternative_qualifications=["Red Seal or Construction Electrician certificate"],
    )
    report = match_candidate_to_job(cand, job)
    assert report.decision == "apply"


def test_unknown_mandatory_education_caps_decision_at_review() -> None:
    cand = Candidate(
        first_name="Pat",
        last_name="Chen",
        seniority="Mid",
        location=Location(city="Toronto", province="ON", country_code="CA"),
        skills=[Skill(name="Python")],
        education=[],
    )
    job = Job(
        title="Backend Engineer",
        company="CloudCo",
        seniority="Mid",
        location=Location(city="Toronto", province="ON", country_code="CA"),
        required_skills=["Python"],
        education_required="Bachelor",
    )
    report = match_candidate_to_job(cand, job)
    assert report.score == 100
    assert report.decision == "review"


def test_ambiguous_related_skill_does_not_auto_qualify() -> None:
    cand = Candidate(
        first_name="Pat",
        last_name="Chen",
        seniority="Mid",
        location=Location(city="Toronto", province="ON", country_code="CA"),
        skills=[Skill(name="SQL")],
    )
    job = Job(
        title="Database Engineer",
        company="DataCo",
        seniority="Mid",
        location=Location(city="Toronto", province="ON", country_code="CA"),
        required_skills=["SQL Server"],
    )
    report = match_candidate_to_job(cand, job)
    assert "SQL Server" in report.missing_required
    assert any("review" in r.casefold() for r in report.reasons)


def test_unsupported_generated_skill_is_rejected() -> None:
    cand = Candidate(first_name="Alex", last_name="Rivera", skills=[Skill(name="Python")])
    resume = TailoredResume(
        headline="Python Developer",
        summary="Developer building reliable Python automation services for internal teams.",
        skills=["Python", "Kubernetes"],
    )
    errors = resume.validate_factual(cand)
    assert any("Kubernetes" in e for e in errors)


def test_lab7_aliases_weighted_ranking_grouped_skills_and_editorial_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    from infrastructure.ollama_client import OllamaLLMClient

    assert Skill(name="REST API").matches("RESTful APIs")
    assert Skill(name="Node.js").matches("NodeJS")
    assert Skill(name="PostgreSQL").matches("Postgres")
    assert Skill(name="Kubernetes").matches("K8s")
    assert Skill(name="JavaScript (ES6+)").matches("JavaScript")
    assert Skill(name="Git/GitHub").matches("Git")
    assert Skill(name="CI/CD Pipelines").matches("CI/CD")
    assert Skill(name="Claude Code").matches("Agentic Coding Tools (e.g., Claude Code, Codex)")
    assert Skill(name="REST API Design").matches("REST APIs")
    assert Skill(name="OpenAI API").matches("Large Language Models (LLMs)")
    assert Skill(name="LLM Integration").matches("Generative AI")
    assert Skill(name="Agentic Workflow Design").matches("AI Agents")
    assert not Skill(name="OpenAI API").matches("Retrieval-Augmented Generation (RAG)")

    weak_role = Experience(
        company="ShopCo",
        title="Coordinator",
        skills=[Skill(name="Excel")],
        key_takeaways=["Scheduled meetings."],
    )
    strong_role = Experience(
        company="DataCo",
        title="Operations Analyst",
        skills=[Skill(name="SQL"), Skill(name="Python")],
        outcomes=[Outcome(numeric=22, change_type="decrease", skill="SQL", evaluation_type="%", process="Errors")],
        key_takeaways=["Built SQL dashboards to monitor fulfillment accuracy."],
    )
    resp = ["Monitor fulfillment accuracy"]
    assert strong_role.relevance_score(
        ["SQL"], required_skills=["SQL"], preferred_skills=["Excel"], responsibilities=resp
    ) > weak_role.relevance_score(["Excel"], required_skills=["SQL"], preferred_skills=["Excel"], responsibilities=resp)

    render_data = _SAMPLE_TAILORED_RESUME.to_render_dict(_SAMPLE_CANDIDATE, matched_skills=["SQL", "Python"])
    grouped_skills = dict(render_data["skills"])
    assert grouped_skills["Data & SQL"].startswith("SQL")
    assert grouped_skills["Languages & backend"].startswith("Python")
    assert "Cycle Counting" in grouped_skills["Additional"]

    bad_key_resume = _SAMPLE_TAILORED_RESUME.model_copy(
        update={"experience_bullets": {"Invented Employer | Role | 2020": ["Did work."]}}
    )
    assert any(
        "does not match Candidate.experience_keys()" in e for e in bad_key_resume.validate_factual(_SAMPLE_CANDIDATE)
    )

    repetitive_letter = CoverLetter(
        hook="I am thrilled to apply for this seamless role at your company today.",
        deep_story="I built SQL dashboards at NorthStar. I led audits. I wrote reports.",
        second_proof="I built a workbook. I automated alerts. I worked with planners.",
        logistics="I live in Calgary. I can work hybrid.",
        close="I look forward to speaking with you soon.",
    )
    style_issues = repetitive_letter.validate_style()
    assert any("thrilled" in w for w in style_issues)
    assert any("starts" in w and "'I'" in w for w in style_issues)

    ctx = build_tailoring_context(
        _SAMPLE_CANDIDATE,
        _SAMPLE_JOB,
        MatchReport(score=90, decision="apply", matched_skills=["SQL"], missing_required=["SAP"]),
        for_cover_letter=True,
    )
    assert "missing_required" not in ctx["match_json"]
    assert "proof_anchors" in ctx["candidate_context"]

    client = OllamaLLMClient()
    assert client.temperature_for("MODEL_WRITER") == pytest.approx(0.3)
    assert client.temperature_for("MODEL_EXTRACT") == pytest.approx(0.0)


def test_phase1_domain_compensation_and_option_resolvers() -> None:
    from domain.job import Compensation
    from domain.text import (
        extract_compensation_spread,
        match_compensation_bracket,
        resolve_option_with_fallback,
    )

    # extract_compensation_spread: yearly, hourly, monthly, and non-pay rejection
    yr = extract_compensation_spread("Base salary range: $120k-$155k CAD plus benefits.")
    assert yr == Compensation(minimum=120000.0, maximum=155000.0, currency="CAD", interval="yearly")
    assert yr.max_or_target() == 155000.0
    assert yr.max_or_target("hourly") == pytest.approx(155000.0 / 2080.0, abs=0.01)
    assert yr.max_or_target("monthly") == pytest.approx(155000.0 / 12.0, abs=0.01)

    hr = extract_compensation_spread("Contract rate: $60-$75/hr USD")
    assert hr == Compensation(minimum=60.0, maximum=75.0, currency="USD", interval="hourly")
    assert hr.max_or_target("yearly") == pytest.approx(75.0 * 2080.0, abs=0.01)

    assert extract_compensation_spread("We raised $50M Series B and have 100-500 employees with 401k.") is None
    assert extract_compensation_spread("Includes a $5,000 signing bonus and 5-7 years experience.") is None

    # Job.with_inferred_compensation
    job = Job(title="ML Engineer", company="NorthStar", job_url="https://example.test/j1")
    inferred_job = job.with_inferred_compensation("Compensation: $120,000 - $155,000 CAD per year")
    assert inferred_job.compensation is not None
    assert inferred_job.compensation.maximum == 155000.0
    preserved_job = inferred_job.with_inferred_compensation("Salary: $200k-$250k")
    assert preserved_job.compensation == inferred_job.compensation

    # resolve_option_with_fallback
    opts = ["Select One", "Bachelor of Science", "Master of Science", "Other"]
    assert resolve_option_with_fallback(opts, ["Master of Science"]) == "Master of Science"
    assert resolve_option_with_fallback(opts, ["Doctorate"], allow_not_listed_fallback=False) is None
    assert resolve_option_with_fallback(opts, ["Doctorate"], allow_not_listed_fallback=True) == "Other"
    assert resolve_option_with_fallback(["Yes", "No"], ["Maybe"], allow_not_listed_fallback=True) is None

    # match_compensation_bracket
    brackets = ["Select", "Under $100k", "$100k - $125k", "$125k - $150k", "$150k+"]
    assert match_compensation_bracket(brackets, 95000) == "Under $100k"
    assert match_compensation_bracket(brackets, 130000) == "$125k - $150k"
    assert match_compensation_bracket(brackets, 155000) == "$150k+"
    assert match_compensation_bracket(["$60k - $80k", "$80k - $100k"], 155000) is None


def test_middle_name_street_address_and_postal_code_standard_matching() -> None:
    cand_full = _SAMPLE_CANDIDATE.model_copy(
        update={
            "middle_name": "Marie",
            "location": Location(
                street_number=123,
                street_name="King St W",
                city="Toronto",
                province="ON",
                country_code="CA",
                postal_code="M5V 2T6",
            ),
    }
    )
    assert cand_full.location is not None
    assert cand_full.location.street_address == "123 King St W"
    assert Location(street_name="450 Bay St").street_address == "450 Bay St"
    assert Location(street_number=123, street_name="123 King St W").street_address == "123 King St W"

    mid_ans = match_standard_field(
        FormField(selector="#mname", label="Middle Name", field_type="text", required=False), cand_full
    )
    init_ans = match_standard_field(
        FormField(selector="#minit", label="Middle Initial", field_type="text", required=False), cand_full
    )
    addr_ans = match_standard_field(
        FormField(selector="#addr", label="Street Address*", field_type="text", required=True), cand_full
    )
    addr1_ans = match_standard_field(
        FormField(selector="#addr1", label="Address Line 1*", field_type="text", required=True), cand_full
    )
    addr2_ans = match_standard_field(
        FormField(selector="#addr2", label="Address Line 2", field_type="text", required=False), cand_full
    )
    postal_ans = match_standard_field(
        FormField(selector="#postal", label="Postal Code / Zip*", field_type="text", required=True), cand_full
    )
    assert mid_ans is not None and mid_ans.value == "Marie"
    assert init_ans is not None and init_ans.value == "M"
    assert addr_ans is not None and addr_ans.value == "123 King St W"
    assert addr1_ans is not None and addr1_ans.value == "123 King St W"
    assert addr2_ans is not None and addr2_ans.value is None and addr2_ans.needs_human is False
    assert postal_ans is not None and postal_ans.value == "M5V 2T6"

    job = Job(title="Operations Analyst", company="Prairie Freight Co.", job_url="https://example.test/apply-addr")
    step_fields = [
        FormField(selector="#mname", label="Middle Name", field_type="text", required=False),
        FormField(selector="#addr", label="Street Address*", field_type="text", required=True),
        FormField(selector="#postal", label="Postal Code / Zip*", field_type="text", required=True),
    ]
    browser_full = _FakeBrowser(steps=[step_fields])
    llm_full = _FakeLLM([])
    rec_full = asyncio.run(fill_application(job, cand_full, browser=browser_full, llm=llm_full))
    assert llm_full.calls == []
    assert browser_full.filled == {
        "#mname": "Marie",
        "#addr": "123 King St W",
        "#postal": "M5V 2T6",
    }
    assert rec_full.unanswered_fields == []

    # When absent from résumé: optional Middle Name is NOT escalated; required Street/Postal escalate at 0 tokens
    cand_minimal = _SAMPLE_CANDIDATE.model_copy(
        update={
            "middle_name": None,
            "location": Location(city="Toronto", province="ON", country_code="CA"),
        }
    )
    browser_min = _FakeBrowser(steps=[step_fields])
    llm_min = _FakeLLM([])
    rec_min = asyncio.run(fill_application(job, cand_minimal, browser=browser_min, llm=llm_min))
    assert llm_min.calls == []
    assert browser_min.filled == {}
    assert rec_min.unanswered_fields == ["Street Address*", "Postal Code / Zip*"]


def test_job_from_posting_maps_fields_and_validates_title() -> None:
    posting = {
        "title": "Senior Python Developer",
        "company_name": "Acme Corp",
        "location": "Austin, TX, US",
        "is_remote": True,
        "job_type": "fulltime",
        "job_url": "https://example.test/jobs/1",
        "job_url_direct": "https://ats.example.test/apply/1?utm_source=board",
        "description": (
            "Requires 4+ years of experience with Python and SQL. Compensation: $140,000 - $160,000 USD/year."
        ),
        "required_skills": ["Python", "SQL"],
        "preferred_skills": ["Docker"],
    }
    job = Job.from_posting(posting=posting)
    assert job.title == "Senior Python Developer"
    assert job.company == "Acme Corp"
    assert job.seniority == "Senior"
    assert job.employment_type == "Full-time"
    assert job.is_remote is True
    assert job.work_mode == "Remote"
    assert job.location is not None and job.location.province == "TX" and job.location.country_code == "US"
    assert job.min_years_experience == 4.0
    assert job.compensation is not None and job.compensation.maximum == 160000.0
    assert job.job_url == "https://ats.example.test/apply/1?utm_source=board"

    with pytest.raises(ValueError):
        Job.from_posting(posting={"company": "Acme Corp"})


def test_ranked_job_and_skipped_job_contracts() -> None:
    job = Job(
        title="Data Engineer",
        company="Acme",
        job_url="https://ats.example.test/jobs/42?utm_source=linkedin",
        required_skills=["Python"],
    )
    report = MatchReport(score=86, decision="apply", matched_skills=["Python"])
    ranked = RankedJob.from_match(job=job, report=report)
    assert ranked.fit_score == 86
    assert ranked.canonical_url == "https://ats.example.test/jobs/42"

    with pytest.raises(ValueError):
        RankedJob.from_match(job=job.model_copy(update={"job_url": None}), report=report)

    skipped = SkippedJob(
        canonical_url="https://ats.example.test/jobs/42",
        reason="obvious_miss",
        detail="Missing required Kubernetes",
        metadata={"source": "filter"},
    )
    assert skipped.reason == "obvious_miss"


def test_experience_key_typo_maps_to_canonical_role() -> None:
    from application.tailoring import _normalize_tailoring_delta
    from domain.tailoring import TailoringDelta

    real_key = _SAMPLE_CANDIDATE.experience_keys()[0]
    misspelled = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets={"NorthStar Logistcs | Operations Analyst | 2023-03": ["Built 4 hub dashboards."]},
        supported_skills=["SQL", "Python"],
    )
    normalized = _normalize_tailoring_delta(misspelled, _SAMPLE_CANDIDATE, ["SQL", "Python"])
    assert list(normalized.experience_bullets) == [real_key]

    # A genuinely invented role must stay unmatched so the factual audit still rejects it.
    invented = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets={"Invented Corp | Lead Engineer | 2099": ["Built imaginary systems."]},
        supported_skills=["SQL"],
    )
    unmatched = _normalize_tailoring_delta(invented, _SAMPLE_CANDIDATE, ["SQL"])
    assert "Invented Corp | Lead Engineer | 2099" in unmatched.experience_bullets


@pytest.mark.parametrize("sponsorship_first", [False, True])
@pytest.mark.parametrize("requires_sponsorship", [False, True])
def test_matching_sponsorship_answers_in_both_orders(sponsorship_first: bool, requires_sponsorship: bool) -> None:
    from application.matching import _evaluate_eligibility

    candidate = Candidate(first_name="Alex", last_name="Example")
    authorization = ProfileFieldPrompt(
        key="work_authorization_ca", selector="#auth", label="Authorized to work in Canada?", field_type="radio"
    )
    sponsorship = ProfileFieldPrompt(
        key="work_authorization_ca", selector="#sponsor", label="Require sponsorship in Canada?", field_type="radio"
    )
    job = Job(
        title="Developer",
        company="Example",
        location=Location(country_code="CA"),
        company_summary="No sponsorship available.",
    )
    blockers, flags = _evaluate_eligibility(candidate, job)
    assert not blockers and any("Sponsorship" in flag for flag in flags)
    answers = [(authorization, "yes"), (sponsorship, "yes" if requires_sponsorship else "no")]
    if sponsorship_first:
        answers.reverse()
    for prompt, value in answers:
        candidate = candidate.apply_single_answer(prompt, value)
        if prompt is sponsorship:
            blockers, flags = _evaluate_eligibility(candidate, job)
            assert bool(blockers) is requires_sponsorship
            assert not any("Sponsorship" in flag for flag in flags)
    assert candidate.sponsorship_for("CA") is requires_sponsorship


@pytest.mark.parametrize("key,country", [("work_authorization_ca", "US"), ("work_authorization_us", "CA")])
def test_authorization_rejects_mismatched_question_country(key: str, country: str) -> None:
    candidate = Candidate(first_name="Alex", last_name="Example")
    prompt = ProfileFieldPrompt(
        key=key, country_code=country, selector="#auth", label="Authorized to work?", field_type="radio"
    )
    with pytest.raises(ValueError, match="country does not match"):
        candidate.apply_single_answer(prompt, "yes")
    assert not candidate.work_authorizations and not candidate.learned_answers

