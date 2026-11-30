# ruff: noqa
"""Moved verbatim from tests/test_pipeline.py (phase 31); shared preamble injected."""

from support import pipeline_preamble as _pipeline

globals().update({name: value for name, value in vars(_pipeline).items() if not name.startswith("__")})

def test_pdf_round_trip_preserves_critical_fields(tmp_path: Path) -> None:
    renderer = ReportLabPdfRenderer()
    out_pdf = tmp_path / "resume.pdf"
    renderer.render("resume", _SAMPLE_TAILORED_RESUME.to_render_dict(_SAMPLE_CANDIDATE), out_pdf)
    extracted = verify_pdf_parseable(out_pdf, [_SAMPLE_CANDIDATE.full_name, "NorthStar Logistics", "22%"])
    assert "SQL" in extracted


def test_candidate_from_parsed_resume_repairs_wrapped_pdf_text() -> None:
    """Regression: pypdf emits wrapped bullets and trailing bullet glyphs; they must not become roles/projects."""
    text = (
        "Denis Example\n"
        "Toronto, ON · denis@example.test · github.com/denis-example/app · linkedin.com/in/denis-example\n"
        " SUMMARY\n"
        " Developer building pipelines.\n"
        " TECHNICAL SKILLS\n"
        " AI / ML: OpenAI API (LLM integration, agent orchestration & workflow automation, prompt & structured-output\n"
        " design), PyTorch (LSTM)\n"
        " Data: SQL Server (T-SQL, indexing), PostgreSQL\n"
        " EXPERIENCE\n"
        " Full-Stack Developer (Internship) · Example Audit · Hamilton, ON 2025 – Present\n"
        " Building and supporting production tools used daily by auditors and analysts.\n"
        " Rebuilding form state management and input validation for 2 data-entry screens in React and\n"
        " TypeScript, improving reliability of core audit workflows.\n"
        " •\n"
        " Results: average form time reduced 20%; first-attempt success\n"
        " ≥90%.\n"
        " •\n"
        " Back-End Developer · Example Labs 2021 – 2022\n"
        " Integrated a large language model into a production app: designed the prompt schema,\n"
        " implemented structured-output parsing, and exposed results through a REST endpoint.\n"
        " •\n"
        " PROJECTS\n"
        " MuscleCuties — cross-platform fitness app · .NET MAUI, C#, SQLite\n"
        " Built with an MCP server and custom hooks.\n"
        " Repository: github.com/denis-example/muscle\n"
        " Designed a normalized 10+ entity schema with migrations.\n"
        " •\n"
        " Admitted — ETL pipeline · Python, Pandas\n"
        " Built an ETL pipeline that cleans student profiles.\n"
        " •\n"
        " EDUCATION\n"
        " Advanced Diploma, Computer Programming & Analysis · Example College · Welland, ON 2024 – 2025\n"
    )
    cand = Candidate.from_parsed_resume(parsed=ParsedResume(sha256="x" * 64, text=text, links=()))

    assert len(cand.experience) == 2
    first, second = cand.experience
    assert (first.title, first.company, first.location) == (
        "Full-Stack Developer (Internship)",
        "Example Audit",
        "Hamilton, ON",
    )
    assert (first.start, first.end) == ("2025", "Present")
    assert first.key_takeaways == [
        "Building and supporting production tools used daily by auditors and analysts.",
        "Rebuilding form state management and input validation for 2 data-entry screens in React and "
        "TypeScript, improving reliability of core audit workflows.",
        "Results: average form time reduced 20%; first-attempt success ≥90%.",
    ]
    assert (second.title, second.company, second.start, second.end) == (
        "Back-End Developer",
        "Example Labs",
        "2021",
        "2022",
    )
    assert all(exp.company != "Unknown" for exp in cand.experience)

    assert [project.name for project in cand.projects] == ["MuscleCuties", "Admitted"]
    assert cand.projects[0].link == "https://github.com/denis-example/muscle"
    assert cand.projects[0].key_takeaways == [
        "Built with an MCP server and custom hooks.",
        "Designed a normalized 10+ entity schema with migrations.",
    ]
    assert cand.projects[1].key_takeaways == ["Built an ETL pipeline that cleans student profiles."]

    assert (cand.education[0].school, cand.education[0].degree, cand.education[0].field_of_study) == (
        "Example College",
        "Advanced Diploma",
        "Computer Programming & Analysis",
    )
    assert cand.has_skill("OpenAI API") and cand.has_skill("LLM integration")
    assert cand.has_skill("SQL Server") and cand.has_skill("T-SQL")
    assert not any("(" in skill.name for skill in cand.skills)
    assert {link.website_name for link in cand.social_links} >= {"LinkedIn", "GitHub"}


def test_pdf_renderer_compacts_dense_resume_to_one_page(tmp_path: Path) -> None:
    """Dense multi-role/multi-project resumes compact & trim trailing bullets to fit 1 page."""
    renderer = ReportLabPdfRenderer()
    dense_data = {
        "name": "Jordan Taylor",
        "contact": ["Toronto, ON", "jordan.taylor@example.test", "555-0199"],
        "headline": "Full Stack Developer",
        "summary": (
            "Full Stack Developer with 5+ years delivering Python, TypeScript, and SQL services "
            "across high-throughput platforms and automated data pipelines."
        ),
        "skills": [
            ("Languages", "Python, TypeScript, JavaScript, SQL, Go"),
            ("Frameworks", "FastAPI, React, Node.js, LangGraph, Playwright"),
            ("Infrastructure", "PostgreSQL, SQLite, Docker, AWS, GitHub Actions"),
        ],
        "experience": [
            {
                "title": f"Senior Software Engineer {idx}",
                "company": f"Example Corp {idx}",
                "location": "Toronto, ON",
                "dates": f"202{idx} – Present",
                "bullets": [
                    f"Built resilient FastAPI microservices handling {10 + b}k req/min with 99.9% uptime."
                    for b in range(5)
                ],
            }
            for idx in range(4)
        ],
        "projects": [
            {
                "name": f"Platform Project {idx}",
                "stack": "Python, React, PostgreSQL",
                "link": f"https://example.test/proj-{idx}",
                "bullets": [
                    f"Automated CI/CD verification cutting release cycle time by {20 + b}% across teams."
                    for b in range(4)
                ],
            }
            for idx in range(3)
        ],
        "certifications": ["AWS Certified Developer – Associate", "CKAD"],
        "education": [
            {
                "degree": "B.Sc. Computer Science",
                "school": "University of Example",
                "dates": "2016 – 2020",
            }
        ],
    }

    from pypdf import PdfReader

    out_pdf = renderer.render("resume", dense_data, tmp_path / "dense_resume.pdf")
    assert out_pdf.exists()
    assert len(PdfReader(out_pdf).pages) == 1


def test_tailor_application_package_generates_pdfs_with_style_warnings_and_reformatted_delta(tmp_path: Path) -> None:
    from application.tailoring import tailor_application_package

    two_role_candidate = _SAMPLE_CANDIDATE.model_copy(
        update={
            "experience": [
                *_SAMPLE_CANDIDATE.experience,
                Experience(
                    company="Maple Supply Co.",
                    title="Inventory Coordinator",
                    start="2021-01",
                    end="2023-02",
                    location="Calgary, AB",
                    skills=[Skill(name="SQL"), Skill(name="Excel")],
                    key_takeaways=[
                        "Tracked weekly stock levels across regional depots.",
                        "Coordinated replenishment schedules with warehouse leads.",
                    ],
                ),
            ]
        }
    ).rollup_skills()

    job = Job(
        title="Operations Analyst",
        company="Prairie Freight Co.",
        required_skills=["SQL", "Python"],
        job_url="https://example.test/jobs/ops-analyst-2",
    )
    report = MatchReport(score=90, decision="apply", matched_skills=["SQL", "Python"])

    # Synthetic LLM delta reproducing the real failure modes:
    # 1) <200 words across summary + experience_bullets for a 2-role candidate (style sparsity warning only)
    # 2) Reformatted experience_bullets key for an existing candidate role
    # 3) Cover letter drafted by the dedicated 5-slot CoverLetter schema
    reformatted_delta = TailoringDelta(
        summary=(
            "Operations analyst experienced in SQL reporting, Python automation, and cycle counting "
            "to keep warehouse inventory accurate for Prairie Freight Co."
        ),
        experience_bullets={
            "Operations Analyst · NorthStar Logistics · Calgary | 2023-03 - Present": [
                "Decreased picking errors by 22% through daily cycle counting and SQL reporting.",
                "Built Python reconciliation checks for regional warehouse operations.",
            ]
        },
        supported_skills=["SQL", "Python"],
    )

    llm = _FakeLLM([reformatted_delta, reformatted_delta, _SAMPLE_COVER_LETTER])
    renderer = ReportLabPdfRenderer()
    pkg = asyncio.run(
        tailor_application_package(
            two_role_candidate,
            job,
            report,
            llm=llm,
            renderer=renderer,
            output_dir=tmp_path / "out_pkg",
        )
    )
    assert pkg.resume_pdf.is_file()
    assert pkg.cover_letter_pdf is not None and pkg.cover_letter_pdf.is_file()
    assert pkg.audit.passed is True
    assert pkg.audit.page_count == 1
    verify_pdf_parseable(pkg.resume_pdf, ["Alex Rivera", "NorthStar Logistics", "22%"])
    verify_pdf_parseable(pkg.cover_letter_pdf, ["Alex Rivera", "Prairie Freight Co."])

    # Guardrail: an invented employer key must still fail factual audit and not render PDFs
    invented_delta = reformatted_delta.model_copy(
        update={"experience_bullets": {"Invented Corp | Lead Engineer | 2022": ["Built imaginary systems."]}}
    )
    with pytest.raises(ValueError, match="audit checks"):
        asyncio.run(
            tailor_application_package(
                two_role_candidate,
                job,
                report,
                llm=_FakeLLM([invented_delta, invented_delta]),
                renderer=renderer,
                output_dir=tmp_path / "out_invented",
            )
        )
    assert not (tmp_path / "out_invented" / "resume.pdf").exists()
    assert not (tmp_path / "out_invented" / "cover_letter.pdf").exists()


def test_pdf_renderer_fits_many_single_bullet_roles_and_logs_pipeline_errors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from pypdf import PdfReader

    from application.orchestrator import ProperSearchState, build_proper_search_workflow

    # Synthetic candidate with 7 single-bullet roles, 4 single-bullet projects, and 2 degrees
    # (reproduces 1-page overflow where trimming bullets > 1 cannot free enough vertical space).
    many_roles = [
        *_SAMPLE_CANDIDATE.experience,
        *[
            Experience(
                company=f"Synthetic Corp {idx}",
                title=f"Software Engineer {idx}",
                start=f"20{17 + idx}-01",
                end=f"20{17 + idx}-12",
                location="Toronto, ON",
                skills=[Skill(name="Python"), Skill(name="SQL")],
                key_takeaways=[
                    f"Engineered distributed Python and SQL backend services for Synthetic Corp {idx} "
                    "across multiple regional fulfillment teams, automating nightly reporting, schema checks, "
                    "and cross-team operational dashboards with full unit test coverage."
                ],
            )
            for idx in range(16)
        ],
    ]
    many_projects = [
        *_SAMPLE_CANDIDATE.projects,
        *[
            Project(
                name=f"Synthetic Project {idx}",
                skills=[Skill(name="Python"), Skill(name="SQL")],
                key_takeaways=[
                    f"Built end-to-end data pipeline component {idx} integrating automated schema validation, "
                    "deterministic PDF export, and continuous quality checks across synthetic test suites."
                ],
            )
            for idx in range(5)
        ],
    ]
    dense_cand = _SAMPLE_CANDIDATE.model_copy(
        update={
            "experience": many_roles,
            "projects": many_projects,
            "education": [
                Education(
                    school="University of Toronto",
                    level="Bachelor",
                    degree="B.Sc.",
                    field_of_study="Computer Science",
                    start="2015-09",
                    end="2019-05",
                ),
                Education(
                    school="York University",
                    level="Diploma",
                    degree="Certificate",
                    field_of_study="Data Engineering",
                    start="2019-09",
                    end="2020-05",
                ),
            ],
        }
    ).rollup_skills()

    job = Job(
        title="Full-Stack Developer",
        company="Prairie Freight Co.",
        required_skills=["Python", "SQL"],
        job_url="https://example.test/jobs/dense-fit",
    )
    delta = TailoringDelta(
        summary=_SAMPLE_TAILORED_RESUME.summary,
        experience_bullets={
            dense_cand.experience_keys()[0]: [
                "Built reliable Python and SQL reporting services for internal operations teams."
            ]
        },
        supported_skills=["Python", "SQL"],
    )

    renderer = ReportLabPdfRenderer()
    out_dir = tmp_path / "dense_pkg"
    pkg = renderer.render_package(
        candidate=dense_cand, job=job, delta=delta, output_dir=out_dir, letter=_SAMPLE_COVER_LETTER
    )
    assert pkg.resume_pdf.is_file()
    assert pkg.cover_letter_pdf is not None and pkg.cover_letter_pdf.is_file()
    assert len(PdfReader(str(pkg.resume_pdf)).pages) == 1
    assert len(PdfReader(str(pkg.cover_letter_pdf)).pages) == 1
    verify_pdf_parseable(pkg.resume_pdf, ["Alex Rivera", "Full-Stack Developer"])
    verify_pdf_parseable(pkg.cover_letter_pdf, ["Alex Rivera", "Prairie Freight Co."])

    # Verify failed render_package cleans up newly created empty folder & orchestrator logs warning
    bad_dir = tmp_path / "bad_pkg"
    bad_delta = delta.model_copy(update={"supported_skills": ["Python", "InventedQuantumTool"]})
    with pytest.raises(ValueError, match="Tailoring audit failed"):
        renderer.render_package(
            candidate=dense_cand, job=job, delta=bad_delta, output_dir=bad_dir, letter=_SAMPLE_COVER_LETTER
        )
    assert not bad_dir.exists()

    applied_store = _FakeApplicationStore()
    skipped_store = _FakeSkippedStore()
    workflow = build_proper_search_workflow(
        parser=_FakeParser(),
        llm=_FakeLLM([delta, delta, _SAMPLE_COVER_LETTER]),
        scraper=_FakeScraper([]),
        package_renderer=_FakePackageRenderer(fail_error=RuntimeError("synthetic render failure")),
        applied_store=applied_store,
        skipped_store=skipped_store,
    )
    posting = {
        "site": "indeed",
        "title": "Full-Stack Developer",
        "company": "Prairie Freight Co.",
        "location": "Calgary, AB",
        "job_url": "https://example.test/jobs/log-err",
        "description": "Python and SQL developer role.",
        "required_skills": ["Python", "SQL"],
    }
    with caplog.at_level(logging.WARNING, logger="application.orchestrator"):
        asyncio.run(
            workflow.ainvoke(
                ProperSearchState(
                    candidate=dense_cand,
                    raw_postings=[posting],
                    output_dir=str(tmp_path / "out_log"),
                    quota=1,
                ),
                config={"configurable": {"thread_id": "log-pipeline-err"}},
            )
        )
    assert any("synthetic render failure" in rec.getMessage() for rec in caplog.records)

