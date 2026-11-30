# ruff: noqa
"""Moved verbatim from tests/test_pipeline.py (phase 31); shared preamble injected."""

from support import pipeline_preamble as _pipeline

globals().update({name: value for name, value in vars(_pipeline).items() if not name.startswith("__")})

def test_fabricated_metric_reusing_existing_number_is_rejected() -> None:
    cand = Candidate(
        first_name="Maya",
        last_name="Patel",
        experience=[
            Experience(
                company="NorthStar",
                title="Analyst",
                start="2023",
                end="Present",
                skills=[Skill(name="Cycle Counting")],
                outcomes=[
                    Outcome(
                        numeric=22,
                        change_type="decrease",
                        skill="Cycle Counting",
                        evaluation_type="%",
                        process="Reduced picking errors",
                    )
                ],
            )
        ],
    ).rollup_skills()
    key = cand.experience_keys()[0]

    bad_unit = TailoredResume(
        headline="Analyst",
        summary="Operations analyst focused on accurate warehouse reporting and inventory audits.",
        skills=["Cycle Counting"],
        experience_bullets={key: ["Reduced picking errors by 22 employees."]},
    )
    assert bad_unit.validate_factual(cand)

    bad_direction = TailoredResume(
        headline="Analyst",
        summary="Operations analyst focused on accurate warehouse reporting and inventory audits.",
        skills=["Cycle Counting"],
        experience_bullets={key: ["Increased warehouse productivity by 22%."]},
    )
    assert bad_direction.validate_factual(cand)

    good = TailoredResume(
        headline="Analyst",
        summary="Operations analyst focused on accurate warehouse reporting and inventory audits.",
        skills=["Cycle Counting"],
        experience_bullets={key: ["Decreased picking errors by 22% through cycle counting."]},
    )
    assert good.validate_factual(cand) == []


def test_repair_preserves_resume_and_cover_letter_types() -> None:
    job = Job(title="Operations Analyst", company="Prairie Freight Co.", required_skills=["SQL", "Python"])
    report = MatchReport(score=90, decision="apply", matched_skills=["SQL", "Python"])

    ctx = build_tailoring_context(_SAMPLE_CANDIDATE, job, report)
    assert "NorthStar Logistics | Operations Analyst | 2023-03" in ctx["candidate_context"]

    bad_resume = _SAMPLE_TAILORED_RESUME.model_copy(update={"summary": "Passionate analyst with 99% accuracy."})
    llm_resume = _FakeLLM([bad_resume, _SAMPLE_TAILORED_RESUME])
    res_doc, res_warnings = asyncio.run(tailor_resume(_SAMPLE_CANDIDATE, job, report, llm=llm_resume))
    assert isinstance(res_doc, TailoredResume)
    assert res_warnings == []
    assert len(llm_resume.calls) == 2

    bad_letter = _SAMPLE_COVER_LETTER.model_copy(update={"close": "I am passionate and thrilled about this role."})
    llm_letter = _FakeLLM([bad_letter, _SAMPLE_COVER_LETTER])
    let_doc, let_warnings = asyncio.run(tailor_cover_letter(_SAMPLE_CANDIDATE, job, report, llm=llm_letter))
    assert isinstance(let_doc, CoverLetter)
    assert let_warnings == []
    assert len(llm_letter.calls) == 2


def test_healthcare_and_finance_credentials_and_comma_metrics(tmp_path: Path) -> None:
    nurse = Candidate(
        first_name="Elena",
        last_name="Kowalski",
        seniority="Mid",
        location=Location(city="Vancouver", province="BC", country_code="CA"),
        experience=[
            Experience(
                company="St. Paul's Hospital",
                title="Registered Nurse",
                employment_type="Per Diem",
                start="2022-05",
                end="Present",
                skills=[Skill(name="Patient Triage"), Skill(name="Electronic Health Records")],
                outcomes=[
                    Outcome(
                        numeric=1200,
                        change_type="achieved",
                        skill="Patient Triage",
                        evaluation_type="patients",
                        process="Triaged acute intake across emergency shifts",
                    ),
                    Outcome(
                        numeric=50000,
                        change_type="decrease",
                        skill="Electronic Health Records",
                        evaluation_type="$",
                        process="Cut charting overtime and supply waste",
                    ),
                ],
                key_takeaways=["Triaged 1,200+ emergency patients and cut $50,000 in annual supply waste."],
            )
        ],
        projects=[
            Project(
                name="Pediatric Clinic Practicum",
                skills=[],
                key_takeaways=["Completed 320-hour clinical rotation in pediatric outpatient care."],
            )
        ],
        education=[Education(school="BCIT", level="Diploma", degree="Diploma", field_of_study="Nursing")],
        certifications=[Certification(name="Basic Life Support", date_achieved="2025")],
    ).rollup_skills()

    hospital_job = Job(
        title="Staff Nurse",
        company="Coastal Health",
        seniority="Mid",
        employment_type="Casual",
        location=Location(city="Vancouver", province="BC", country_code="CA"),
        required_skills=["Patient Triage", "EHR", "BLS certification"],
        education_required="Diploma",
    )
    report = match_candidate_to_job(nurse, hospital_job)
    assert report.score == 100
    assert report.decision == "apply"

    exp_key = nurse.experience_keys()[0]
    tailored = TailoredResume(
        headline="Registered Nurse | Acute Triage & EHR Documentation",
        summary="Registered Nurse caring for 1,200 patients across acute emergency shifts in Vancouver.",
        skills=["Patient Triage", "Electronic Health Records"],
        experience_bullets={
            exp_key: [
                "Triaged 1,200 patients across high-acuity emergency shifts.",
                "Reduced charting overtime and supply waste by $50,000 annually.",
            ]
        },
        project_bullets={"Pediatric Clinic Practicum": ["Delivered family-centered pediatric outpatient care."]},
    )
    assert tailored.validate_factual(nurse) == []

    pdf_path = tmp_path / "nurse_resume.pdf"
    ReportLabPdfRenderer().render("resume", tailored.to_render_dict(nurse), pdf_path)
    extracted = verify_pdf_parseable(pdf_path, ["Elena Kowalski", "Pediatric Clinic Practicum", "$50,000"])
    assert "Pediatric Clinic Practicum —" not in extracted


def test_workday_autofill_resume_gate_advances_to_form_and_fills_listbox_fields() -> None:
    cand = _SAMPLE_CANDIDATE.model_copy(
        update={
            "email": "alex@example.test",
            "phone_number": "416-555-0199",
            "location": Location(city="Toronto", province="ON", country_code="CA", postal_code="M5V 2T6"),
        }
    )
    job = Job(
        title="Associate Full-Stack Developer",
        company="TravelTech Corp",
        job_url="https://example.myworkdayjobs.test/en-US/Careers/job/Toronto/Associate-Developer_R5934",
    )

    autofill_step = [
        FormField(
            selector="input[type='file'] >> nth=0",
            label="Select files",
            field_type="file",
            required=False,
        )
    ]
    my_info_step = [
        FormField(selector="#country", label="Country*", field_type="select", options=[], required=True),
        FormField(selector="#fname", label="First Name*", field_type="text", required=True),
        FormField(selector="#lname", label="Last Name*", field_type="text", required=True),
        FormField(selector="#city", label="City*", field_type="text", required=True),
        FormField(selector="#province", label="Province or Territory*", field_type="select", options=[], required=True),
        FormField(selector="#postal", label="Postal Code*", field_type="text", required=True),
        FormField(selector="#phone-type", label="Phone Device Type*", field_type="select", options=[], required=True),
        FormField(selector="#phone", label="Phone Number*", field_type="text", required=True),
        FormField(selector="#phone-ext", label="Phone Extension", field_type="text", required=False),
        FormField(
            selector="#work-auth",
            label="Are you legally authorized to work in Canada?*",
            field_type="select",
            options=[],
            required=True,
        ),
    ]

    browser = _FakeBrowser(steps=[autofill_step, my_info_step])
    llm = _FakeLLM([FormFillPlan(answers=[FieldAnswer(selector="#phone-ext", value=None, needs_human=False)])])

    record = asyncio.run(fill_application(job, cand, browser=browser, llm=llm, resume_pdf="/tmp/tailored_resume.pdf"))
    assert browser.prefer_autofill_calls == [True]
    assert browser.uploaded == {"input[type='file'] >> nth=0": "/tmp/tailored_resume.pdf"}
    assert browser.advanced_steps == 1
    assert browser.filled == {
        "#country": "Canada",
        "#fname": "Alex",
        "#lname": "Rivera",
        "#city": "Toronto",
        "#province": "Ontario",
        "#postal": "M5V 2T6",
        "#phone-type": "Mobile",
        "#phone": "416-555-0199",
    }
    assert "#phone-ext" not in browser.filled
    assert record.unanswered_fields == ["Are you legally authorized to work in Canada?*"]


def test_retry_placeholder_selects_duplicate_resume_guard_and_active_tab_selection(tmp_path: Path) -> None:
    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@example.test"})
    job = _SAMPLE_JOB.model_copy(update={"job_url": "https://ats.example.test/jobs/edge-1"})

    # Placeholder select value ("- Select -") must NOT be treated as already filled;
    # already-uploaded resume file input must prevent duplicate upload to a second generic file input.
    fields = [
        FormField(
            selector="#auth",
            label="Are you legally authorized to work in Canada?*",
            field_type="select",
            options=["- Select -", "Yes", "No"],
            required=True,
            current_value="- Select -",
        ),
        FormField(
            selector="#resume",
            label="Resume",
            field_type="file",
            required=True,
            current_value="resume.pdf",
        ),
        FormField(
            selector="#other-file",
            label="Select file",
            field_type="file",
            required=False,
            current_value="",
        ),
    ]
    browser = _FakeBrowser(steps=[fields])
    llm = _FakeLLM([])
    rec = asyncio.run(
        fill_application(
            job,
            cand,
            browser=browser,
            llm=llm,
            resume_pdf="/tmp/resume.pdf",
            resume_current_page=True,
        )
    )
    assert rec.unanswered_fields == ["Are you legally authorized to work in Canada?*"]
    assert browser.uploaded == {}

    # has_active_page keeps active job tab instead of hijacking an unrelated tab
    class _Tab:
        def __init__(self, url: str, closed: bool = False) -> None:
            self.url = url
            self._closed = closed
            self.focused = 0

        def is_closed(self) -> bool:
            return self._closed

        async def bring_to_front(self) -> None:
            self.focused += 1

    class _Ctx:
        def __init__(self, pages: list[_Tab]) -> None:
            self.pages = pages

    drv = PlaywrightFormDriver(headless=True)
    ats_tab = _Tab("https://ats.example.test/apply/step-2")
    gmail_tab = _Tab("https://mail.google.com/mail/u/0/")
    blank_tab = _Tab("about:blank")
    drv.context = _Ctx([ats_tab, gmail_tab, blank_tab])  # type: ignore[assignment]
    drv.page = ats_tab  # type: ignore[assignment]

    assert asyncio.run(drv.has_active_page()) is True
    assert drv.page is ats_tab

    # When current page is closed, falls back to last non-blank http(s) tab (skipping about:blank)
    ats_tab._closed = True
    assert asyncio.run(drv.has_active_page()) is True
    assert drv.page is gmail_tab


def test_candidate_from_parsed_resume_extracts_structured_fields_and_leaves_unknowns_unset() -> None:
    synthetic_resume = ParsedResume(
        sha256="abc123",
        text=(
            "Jordan Taylor\n"
            "Toronto, ON | jordan.taylor@example.test | 416-555-0199 | Open to Remote\n"
            "Authorized to work in Canada. No sponsorship required.\n"
            "Target Pay: $115,000 - $130,000 CAD/year\n"
            "\n"
            "Experience\n"
            "Senior Data Engineer | Northwind Analytics | Jan 2022 - Dec 2024\n"
            "- Reduced ETL pipeline latency by 40% across 1200 users.\n"
            "Skills: Python, SQL, Airflow\n"
            "Data Analyst | Maple Logistics | Jan 2020 - Dec 2021\n"
            "- Increased forecast accuracy by 15%.\n"
            "\n"
            "Projects\n"
            "Telemetry Hub | Python, PostgreSQL | https://github.com/example/telemetry\n"
            "- Cut query runtime by 300 ms.\n"
            "\n"
            "Education\n"
            "B.Sc. in Computer Science, University of Toronto (2015 - 2019)\n"
            "\n"
            "Certifications\n"
            "AWS Certified Data Engineer | 2023\n"
            "\n"
            "Languages\n"
            "English, French\n"
            "\n"
            "Skills\n"
            "Backend: Python, sql, Docker\n"
        ),
        links=("https://www.linkedin.com/in/jordan-taylor-test",),
    )
    cand = Candidate.from_parsed_resume(parsed=synthetic_resume)
    assert cand.first_name == "Jordan"
    assert cand.last_name == "Taylor"
    assert cand.email == "jordan.taylor@example.test"
    assert cand.phone_number == "416-555-0199"
    assert cand.location is not None
    assert (cand.location.city, cand.location.province, cand.location.country_code) == ("Toronto", "ON", "CA")
    assert cand.work_mode_preference == "Remote"
    assert cand.seniority == "Senior"
    assert cand.estimated_years_experience() == 5.0
    assert len(cand.experience) == 2
    assert len(cand.experience[0].outcomes) == 1
    assert len(cand.projects) == 1
    assert cand.projects[0].link == "https://github.com/example/telemetry"
    assert cand.education[0].level == "Bachelor"
    assert cand.education[0].field_of_study == "Computer Science"
    assert cand.certifications[0].date_achieved == "2023"
    assert cand.languages == ["English", "French"]
    assert cand.has_skill("Python") and cand.has_skill("Airflow") and cand.has_skill("Docker")
    assert cand.work_auth_for("CA") is not None and cand.work_auth_for("CA").authorized is True
    assert cand.work_auth_for("CA").sponsorship_required is False
    assert cand.desired_compensation is not None and cand.desired_compensation.maximum == 130000.0
    assert any(s.website_name == "LinkedIn" for s in cand.social_links)

    minimal = Candidate.from_parsed_resume(parsed=ParsedResume(sha256="min", text="Alex Rivera\n"))
    assert minimal.first_name == "Alex"
    assert minimal.last_name == "Rivera"
    assert minimal.location is None
    assert minimal.seniority is None
    assert minimal.work_authorizations == []
    assert minimal.work_mode_preference is None
    assert minimal.desired_compensation is None


def test_tailored_resume_groups_skills_composes_headline_and_rejects_third_person() -> None:
    resume = _SAMPLE_TAILORED_RESUME.model_copy(update={"headline": "Supply Chain Operations Analyst"})
    data = resume.to_render_dict(_SAMPLE_CANDIDATE, matched_skills=["SQL", "Python"])
    assert data["headline"] == "Supply Chain Operations Analyst — SQL, Python"

    groups = dict(data["skills"])
    assert groups["Data & SQL"].startswith("SQL")
    assert groups["Languages & backend"].startswith("Python")
    assert all("(" not in value for value in groups.values())

    third_person = _SAMPLE_TAILORED_RESUME.model_copy(
        update={"summary": "Alex Rivera is a mid-level analyst. He builds SQL dashboards for logistics teams."}
    )
    assert any("first person" in problem for problem in third_person.validate_voice(_SAMPLE_CANDIDATE))
    assert _SAMPLE_TAILORED_RESUME.validate_voice(_SAMPLE_CANDIDATE) == []


def test_tailoring_delta_audit_report_and_application_package(tmp_path: Path) -> None:
    delta = TailoringDelta(
        summary="Python data engineer.",
        experience_bullets={"Acme | Data Engineer | 2022": ["Built ETL"]},
        supported_skills=["Python"],
    )
    assert delta.supported_skills == ["Python"]

    audit = TailoringAuditReport(
        rule_results={"factual": True, "style": True, "one_page": True},
        page_count=1,
        passed=True,
    )
    pkg = ApplicationPackage(
        resume_pdf=tmp_path / "resume.pdf",
        cover_letter_pdf=tmp_path / "cover.pdf",
        audit=audit,
        quality=golden_report(),
    )
    assert pkg.audit.passed is True

    with pytest.raises(ValidationError):
        TailoringAuditReport(rule_results={}, page_count=1, passed=True)
    with pytest.raises(ValidationError):
        TailoringAuditReport(rule_results={"factual": False}, page_count=1, passed=True)
    with pytest.raises(ValidationError):
        TailoringAuditReport(rule_results={"factual": True}, page_count=1, passed=False)
    with pytest.raises(ValidationError):
        TailoringAuditReport(rule_results={"factual": True}, page_count=2, passed=True)  # type: ignore[arg-type]


def test_phase2_tailor_application_package_repair_and_audit(tmp_path: Path) -> None:
    from application.tailoring import tailor_application_package

    job = Job(title="Operations Analyst", company="Prairie Freight Co.", required_skills=["SQL", "Python"])
    report = MatchReport(score=90, decision="apply", matched_skills=["SQL", "Python"])
    exp_key = _SAMPLE_CANDIDATE.experience_keys()[0]

    bad_delta = TailoringDelta(
        summary="Passionate operations analyst with 99% accuracy.",
        experience_bullets={exp_key: ["Decreased picking errors by 22% using cycle counting."]},
        supported_skills=["SQL"],
    )
    good_delta = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets={
            exp_key: [
                "Decreased picking errors by 22% through daily cycle counting and SQL reporting.",
                "Built automated Python checks for warehouse inventory reconciliation.",
            ]
        },
        supported_skills=["SQL", "Python"],
    )

    llm = _FakeLLM([bad_delta, good_delta, _SAMPLE_COVER_LETTER])
    renderer = _FakePackageRenderer()
    pkg = asyncio.run(
        tailor_application_package(
            _SAMPLE_CANDIDATE,
            job,
            report,
            llm=llm,
            renderer=renderer,
            output_dir=tmp_path / "pkg",
        )
    )
    assert pkg.audit.passed is True
    assert pkg.resume_pdf.is_file()
    assert pkg.cover_letter_pdf is not None and pkg.cover_letter_pdf.is_file()
    assert llm.calls == [(TailoringDelta, 2048), (TailoringDelta, 2048), (CoverLetter, 1536)]

    # Persistent failure after 1 repair raises ValueError and never calls renderer
    llm_fail = _FakeLLM([bad_delta, bad_delta])
    renderer_fail = _FakePackageRenderer()
    with pytest.raises(ValueError, match="audit checks"):
        asyncio.run(
            tailor_application_package(
                _SAMPLE_CANDIDATE,
                job,
                report,
                llm=llm_fail,
                renderer=renderer_fail,
                output_dir=tmp_path / "pkg_fail",
            )
        )
    assert renderer_fail.calls == []


def test_cover_letter_uses_dedicated_five_slot_schema(tmp_path: Path) -> None:
    from application.tailoring import tailor_application_package
    from presentation.pdf_renderer import ReportLabPdfRenderer

    job = Job(title="Operations Analyst", company="Prairie Freight Co.", required_skills=["SQL", "Python"])
    report = MatchReport(score=90, decision="apply", matched_skills=["SQL", "Python"])
    delta = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets=_SAMPLE_TAILORED_RESUME.experience_bullets,
        supported_skills=_SAMPLE_TAILORED_RESUME.skills,
    )

    # The shared delta must no longer be able to carry (or collapse) the letter.
    assert "cover_paragraphs" not in TailoringDelta.model_fields

    llm = _FakeLLM([delta, _SAMPLE_COVER_LETTER])
    pkg = asyncio.run(
        tailor_application_package(
            _SAMPLE_CANDIDATE,
            job,
            report,
            llm=llm,
            renderer=ReportLabPdfRenderer(),
            output_dir=tmp_path / "pkg",
        )
    )
    assert llm.calls == [(TailoringDelta, 2048), (CoverLetter, 1536)]
    assert pkg.cover_letter_pdf is not None and pkg.cover_letter_pdf.is_file()
    assert not (tmp_path / "pkg" / "_rejected_cover_letter.json").exists()
    assert not any("Cover letter" in warning for warning in pkg.warnings)


def test_cover_letter_failure_degrades_to_resume_only_with_dump(tmp_path: Path) -> None:
    from application.tailoring import tailor_application_package
    from presentation.pdf_renderer import ReportLabPdfRenderer

    job = Job(title="Operations Analyst", company="Prairie Freight Co.", required_skills=["SQL", "Python"])
    report = MatchReport(score=90, decision="apply", matched_skills=["SQL", "Python"])
    delta = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets=_SAMPLE_TAILORED_RESUME.experience_bullets,
        supported_skills=_SAMPLE_TAILORED_RESUME.skills,
    )

    llm = _FakeLLM([delta, RuntimeError("synthetic letter failure")])
    pkg = asyncio.run(
        tailor_application_package(
            _SAMPLE_CANDIDATE,
            job,
            report,
            llm=llm,
            renderer=ReportLabPdfRenderer(),
            output_dir=tmp_path / "pkg",
        )
    )
    assert pkg.resume_pdf.is_file()
    assert pkg.cover_letter_pdf is None
    assert not (tmp_path / "pkg" / "cover_letter.pdf").exists()
    assert any("Cover letter skipped" in warning for warning in pkg.warnings)
    assert pkg.audit.passed is True

    rejected = json.loads((tmp_path / "pkg" / "_rejected_cover_letter.json").read_text(encoding="utf-8"))
    assert "synthetic letter failure" in json.dumps(rejected)


def test_fabricated_cover_letter_is_dumped_and_resume_still_renders(tmp_path: Path) -> None:
    from application.tailoring import tailor_application_package
    from presentation.pdf_renderer import ReportLabPdfRenderer

    job = Job(title="Operations Analyst", company="Prairie Freight Co.", required_skills=["SQL", "Python"])
    report = MatchReport(score=90, decision="apply", matched_skills=["SQL", "Python"])
    delta = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets=_SAMPLE_TAILORED_RESUME.experience_bullets,
        supported_skills=_SAMPLE_TAILORED_RESUME.skills,
    )
    fabricated = _SAMPLE_COVER_LETTER.model_copy(
        update={"close": "Cut warehouse costs by 87% within 3 weeks of joining."}
    )
    assert fabricated.validate_factual(_SAMPLE_CANDIDATE)

    # 1 draft + 1 repair attempt, both still fabricated -> rejected, dumped, résumé preserved.
    llm = _FakeLLM([delta, fabricated, fabricated])
    pkg = asyncio.run(
        tailor_application_package(
            _SAMPLE_CANDIDATE,
            job,
            report,
            llm=llm,
            renderer=ReportLabPdfRenderer(),
            output_dir=tmp_path / "pkg",
        )
    )
    assert pkg.resume_pdf.is_file()
    assert pkg.cover_letter_pdf is None
    rejected = json.loads((tmp_path / "pkg" / "_rejected_cover_letter.json").read_text(encoding="utf-8"))
    assert rejected["draft"]["close"] == "Cut warehouse costs by 87% within 3 weeks of joining."
    assert rejected["errors"]


def test_resume_only_package_reaches_review_without_skipping(tmp_path: Path, monkeypatch: Any) -> None:
    import application.orchestrator as orchestration

    posting = {
        "company": "Intuit",
        "title": "Operations Analyst",
        "location": "Calgary, AB",
        "job_url": "https://jobs.example.test/intuit",
        "description": "Required: SQL, Python, Cycle Counting. Bachelor degree required.",
    }
    resume_pdf = tmp_path / "resume.pdf"
    resume_pdf.write_bytes(b"%PDF-1.4\n%fake\n")
    package = ApplicationPackage(
        resume_pdf=resume_pdf,
        cover_letter_pdf=None,
        audit=TailoringAuditReport(
            rule_results={"factual_resume": True, "resume_one_page": True}, page_count=1, passed=True
        ),
        quality=golden_report(),
        warnings=["Cover letter skipped: synthetic"],
    )

    async def tailor(*args: Any, **kwargs: Any) -> ApplicationPackage:
        return package

    monkeypatch.setattr(orchestration, "tailor_application_package", tailor)
    workflow = orchestration.build_proper_search_workflow(
        parser=None,
        llm=_FakeLLM([]),
        scraper=None,
        package_renderer=_FakePackageRenderer(),
        applied_store=_FakeApplicationStore(),
        skipped_store=_FakeSkippedStore(),
    )
    config = {"configurable": {"thread_id": "resume-only-package"}}
    result = asyncio.run(
        workflow.ainvoke(
            orchestration.ProperSearchState(
                candidate=_SAMPLE_CANDIDATE, raw_postings=[posting], output_dir=str(tmp_path / "out")
            ),
            config=config,
        )
    )
    payload = result["__interrupt__"][0].value
    if payload["stage"] == "approve_review_job":
        result = asyncio.run(workflow.ainvoke(Command(resume="approve"), config=config))
        payload = result["__interrupt__"][0].value
    assert payload["stage"] == "review_submission"
    assert "paths" not in payload
    assert payload["warnings"] == ["Cover letter skipped: synthetic"]
    assert result.get("pending_skip") is None


def test_phase3_application_package_renderer_1page_and_audit(tmp_path: Path) -> None:
    from pypdf import PdfReader

    from domain.tailoring import TailoringDelta
    from presentation.pdf_renderer import ReportLabPdfRenderer

    renderer = ReportLabPdfRenderer()
    delta = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets=_SAMPLE_TAILORED_RESUME.experience_bullets,
        supported_skills=_SAMPLE_TAILORED_RESUME.skills,
    )

    pkg = renderer.render_package(
        candidate=_SAMPLE_CANDIDATE,
        job=_SAMPLE_JOB,
        delta=delta,
        output_dir=tmp_path / "pkg",
        letter=_SAMPLE_COVER_LETTER,
    )
    assert pkg.resume_pdf.is_file()
    assert pkg.cover_letter_pdf is not None and pkg.cover_letter_pdf.is_file()
    assert len(PdfReader(str(pkg.resume_pdf)).pages) == 1
    assert len(PdfReader(str(pkg.cover_letter_pdf)).pages) == 1
    assert pkg.audit.page_count == 1
    assert pkg.audit.passed is True
    assert all(pkg.audit.rule_results.values())

    bad_delta = delta.model_copy(update={"supported_skills": ["SQL", "InventedQuantumTool"]})
    with pytest.raises(ValueError, match="Tailoring audit failed"):
        renderer.render_package(
            candidate=_SAMPLE_CANDIDATE,
            job=_SAMPLE_JOB,
            delta=bad_delta,
            output_dir=tmp_path / "pkg_bad",
        )

    with pytest.raises(ValueError, match="Unsafe output_dir"):
        renderer.render_package(
            candidate=_SAMPLE_CANDIDATE,
            job=_SAMPLE_JOB,
            delta=delta,
            output_dir=Path("../escape"),
        )


def test_tailoring_audit_blocks_job_systems_missing_from_candidate() -> None:
    from application.tailoring import audit_tailoring_delta
    from domain.tailoring import TailoringDelta

    job = _SAMPLE_JOB.model_copy(
        update={"required_skills": ["SQL", "Python"], "preferred_skills": ["Workday", "PointClickCare"]}
    )
    delta = TailoringDelta(
        summary="Data engineer building certified extracts from Workday and PointClickCare with SQL and Python.",
        experience_bullets=_SAMPLE_TAILORED_RESUME.experience_bullets,
        supported_skills=_SAMPLE_TAILORED_RESUME.skills,
    )
    rules, errors = audit_tailoring_delta(delta, _SAMPLE_CANDIDATE, job)
    assert rules["factual_resume"] is False
    assert any("Workday" in error for error in errors)


def test_tailoring_delta_moves_project_bullets_out_of_experience() -> None:
    from application.tailoring import _normalize_tailoring_delta
    from domain.tailoring import TailoredResume, TailoringDelta

    delta = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets={
            "Demand Forecast Workbook": ["Automated reorder alerts in Python, cutting stockouts by 15%."]
        },
        supported_skills=["SQL", "Python"],
    )
    normalized = _normalize_tailoring_delta(delta, _SAMPLE_CANDIDATE, ["SQL", "Python"])
    assert "Demand Forecast Workbook" not in normalized.experience_bullets
    assert normalized.project_bullets["Demand Forecast Workbook"] == [
        "Automated reorder alerts in Python, cutting stockouts by 15%."
    ]

    resume = TailoredResume(
        headline="Supply Chain Operations Analyst",
        summary=normalized.summary,
        skills=normalized.supported_skills,
        experience_bullets=normalized.experience_bullets,
        project_bullets=normalized.project_bullets,
    )
    render_data = resume.to_render_dict(_SAMPLE_CANDIDATE)
    assert render_data["projects"][0]["bullets"] == [
        "Automated reorder alerts in Python, cutting stockouts by 15%."
    ]



