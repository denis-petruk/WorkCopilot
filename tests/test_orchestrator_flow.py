"""Phase 11-12: orchestrator telemetry, review payload, floor skip, and the env-only lane."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from support.quality_fixtures import golden_candidate, golden_report

import application.orchestrator as orchestrator
from application.orchestrator import ProperSearchState, build_default_serde, build_proper_search_workflow
from domain.application import ApplicationRecord, EmailSetupStatus, FormFillOutcome
from domain.search import SkippedJob
from domain.tailoring import ApplicationPackage, TailoringAuditReport


class _Applied:
    def __init__(self) -> None:
        self.saved: list[ApplicationRecord] = []

    def get_by_url(self, job_url: str) -> None:
        return None

    def save(self, record: ApplicationRecord) -> None:
        self.saved.append(record)

    def applied_urls(self) -> frozenset[str]:
        return frozenset()

    def applied_fingerprints(self) -> frozenset[tuple[str, str, str]]:
        return frozenset()


class _Skipped:
    def __init__(self) -> None:
        self.records: list[SkippedJob] = []

    def get_by_url(self, *, url: str) -> None:
        return None

    def save(self, *, record: SkippedJob) -> None:
        self.records.append(record)


class _Renderer:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.calls = 0

    def render_package(self, **kwargs: Any) -> ApplicationPackage:
        self.calls += 1
        return _package(self.tmp_path)


def _package(tmp_path: Path) -> ApplicationPackage:
    return ApplicationPackage(
        resume_pdf=tmp_path / "resume.pdf",
        cover_letter_pdf=None,
        audit=TailoringAuditReport(rule_results={"one_page": True}, page_count=1, passed=True),
        quality=golden_report(),
    )


class _Browser:
    def __init__(self, blocker: str | None = None) -> None:
        self.blocker = blocker

    async def detect_blocker(self) -> str | None:
        return self.blocker

    async def detect_auth_screen(self) -> None:
        return None


class _Provisioner:
    def inspect(self, email: str | None, override: Any = None) -> EmailSetupStatus:
        return EmailSetupStatus(
            provider="gmail",
            email=email or "",
            ready=False,
            missing=["gmail_oauth_path"],
            instructions=["Authorize Gmail MCP."],
        )


def _posting() -> dict[str, Any]:
    return {
        "company": "Cedar Labs",
        "title": "Data Analyst",
        "location": "Toronto, ON",
        "job_url": "https://jobs.example.test/cedar",
        "description": "Required SQL and Python.",
    }


def _workflow(tmp_path: Path, **overrides: Any) -> Any:
    options: dict[str, Any] = {
        "parser": None,
        "llm": object(),
        "scraper": None,
        "package_renderer": _Renderer(tmp_path),
        "applied_store": _Applied(),
        "skipped_store": _Skipped(),
    }
    options.update(overrides)
    return build_proper_search_workflow(**options)


def _state(**updates: Any) -> ProperSearchState:
    values: dict[str, Any] = {
        "candidate": golden_candidate(),
        "raw_postings": [_posting()],
        "query": "",
        "quota": 1,
        "output_dir": "output",
        "auto_fill": True,
    }
    values.update(updates)
    return ProperSearchState.model_validate(values)


def test_msgpack_allowlist_has_quality_models() -> None:
    modules = build_default_serde()._allowed_msgpack_modules
    assert ("domain.tailoring", "ResumeQualityReport") in modules
    assert ("domain.tailoring", "MetricBand") in modules
    assert "deque" not in str(modules)
    assert len(modules) == 38


@pytest.mark.parametrize("value", [None, "0", "true"])
def test_both_gates_interrupt_outside_the_lane(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("JOB_AGENT_TEST_LANE", raising=False)
    else:
        monkeypatch.setenv("JOB_AGENT_TEST_LANE", value)
    workflow = _workflow(Path("."), email_provisioner=_Provisioner())
    result = asyncio.run(
        workflow.ainvoke(_state(), {"configurable": {"thread_id": f"lane-{value}"}})
    )
    assert result["__interrupt__"][0].value["stage"] == "configure_email_mcp"


def test_lane_skips_only_email_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOB_AGENT_TEST_LANE", "1")
    from support.fake_ats import FakeAtsBrowser

    workflow = _workflow(Path("."), email_provisioner=_Provisioner(), browser=FakeAtsBrowser())
    result = asyncio.run(
        workflow.ainvoke(_state(quota=0), {"configurable": {"thread_id": "lane-on"}})
    )
    assert result["email_verification_skipped"] is True
    assert result["test_lane"] is True
    assert "__interrupt__" not in result


def test_review_payload_carries_telemetry_and_quality(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("JOB_AGENT_TEST_LANE", raising=False)

    async def fake_fill(job: Any, candidate: Any, **kwargs: Any) -> FormFillOutcome:
        return FormFillOutcome(
            record=ApplicationRecord(
                job_url=job.job_url or "https://jobs.example.test/cedar",
                company=job.company,
                title=job.title,
                unanswered_fields=["Question?"],
            ),
            attempts=3,
            retry_exhausted=True,
        )

    monkeypatch.setattr(orchestrator, "fill_application_with_retries", fake_fill)
    _apply_match(monkeypatch)
    workflow = _workflow(tmp_path, browser=_Browser(blocker="CAPTCHA challenge"))
    monkeypatch.setattr(orchestrator, "tailor_application_package", _fake_tailor(tmp_path))
    result = asyncio.run(workflow.ainvoke(_state(), {"configurable": {"thread_id": "payload"}}))
    payload = result["__interrupt__"][0].value
    assert payload["stage"] == "review_submission"
    assert payload["blocked"] is True
    assert payload["retry_exhausted"] is True
    assert payload["audit"] == {"page_count": 1, "passed": True}
    assert payload["quality"]["quality_score"] == 100
    assert "paths" not in payload


def test_quality_floor_skips_without_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from application.tailoring import QualityFloorError

    skipped = _Skipped()

    async def floor(*args: Any, **kwargs: Any) -> ApplicationPackage:
        raise QualityFloorError("metric_density")

    _apply_match(monkeypatch)
    monkeypatch.setattr(orchestrator, "tailor_application_package", floor)
    workflow = _workflow(tmp_path, skipped_store=skipped)
    result = asyncio.run(workflow.ainvoke(_state(), {"configurable": {"thread_id": "floor"}}))
    assert "__interrupt__" not in result
    assert skipped.records[0].reason == "pipeline_error"
    assert skipped.records[0].detail == "quality_floor:metric_density"


def test_state_scalars_survive_memory_saver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orchestrator, "tailor_application_package", _fake_tailor(tmp_path))
    workflow = _workflow(tmp_path)
    config = {"configurable": {"thread_id": "scalars"}}
    asyncio.run(workflow.ainvoke(_state(), config))
    values = workflow.get_state(config).values
    assert values["test_lane"] is False
    assert values["fill_attempt"] == 0
    assert values["retry_exhausted"] is False
    assert values["review_blocked"] is False


def _apply_match(monkeypatch: pytest.MonkeyPatch) -> None:
    from domain.matching import MatchReport

    monkeypatch.setattr(
        orchestrator,
        "match_candidate_to_job",
        lambda candidate, job: MatchReport(score=90, decision="apply", matched_skills=["SQL", "Python"]),
    )


def _fake_tailor(tmp_path: Path) -> Any:
    async def tailor(*args: Any, **kwargs: Any) -> ApplicationPackage:
        return _package(tmp_path)

    return tailor


def test_lane_rejects_live_browser_at_workflow_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure.mcp_browser_server import McpBrowserFormDriver
    from infrastructure.playwright_driver import PlaywrightFormDriver

    browser = McpBrowserFormDriver(PlaywrightFormDriver())
    monkeypatch.setenv("JOB_AGENT_TEST_LANE", "1")
    with pytest.raises(ValueError, match="synthetic"):
        _workflow(Path("."), browser=browser)


@pytest.mark.parametrize(
    ("resume_value", "expect_approved"),
    [
        ({"approved": True}, True),
        ({"approved": False}, False),
        ({"approved": "yes"}, False),
        (True, True),
        (False, False),
        ("approve", True),
        ("no", False),
    ],
)
def test_approve_review_job_accepts_dict_bool_and_string(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resume_value: Any,
    expect_approved: bool,
) -> None:
    from langgraph.types import Command

    from domain.matching import MatchReport

    monkeypatch.delenv("JOB_AGENT_TEST_LANE", raising=False)
    monkeypatch.setattr(
        orchestrator,
        "match_candidate_to_job",
        lambda candidate, job: MatchReport(score=65, decision="review", matched_skills=["SQL"], reasons=["Borderline"]),
    )
    monkeypatch.setattr(orchestrator, "tailor_application_package", _fake_tailor(tmp_path))

    skipped = _Skipped()
    workflow = _workflow(tmp_path, skipped_store=skipped)
    config = {"configurable": {"thread_id": f"approve-{resume_value!r}"}}
    first = asyncio.run(workflow.ainvoke(_state(auto_fill=False), config))
    assert first["__interrupt__"][0].value["stage"] == "approve_review_job"

    resumed = asyncio.run(workflow.ainvoke(Command(resume=resume_value), config))
    if expect_approved:
        assert resumed["__interrupt__"][0].value["stage"] == "review_submission"
        assert skipped.records == []
    else:
        assert "__interrupt__" not in resumed
        assert len(skipped.records) == 1
        assert skipped.records[0].reason == "review_declined"


def test_prepare_search_reads_direct_url_via_browser_and_bypasses_scraper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("JOB_AGENT_TEST_LANE", raising=False)

    class _DirectUrlBrowser(_Browser):
        def __init__(self) -> None:
            super().__init__()
            self.read_urls: list[str] = []

        async def read_job_posting(self, url: str) -> dict[str, Any]:
            self.read_urls.append(url)
            return _posting() | {"job_url": url}

    class _ExplodingScraper:
        def scrape(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            raise AssertionError("scraper.scrape should not be called for a direct URL")

    async def _exploding_parse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("parse_search_query should not be called for a direct URL")

    monkeypatch.setattr(orchestrator, "parse_search_query", _exploding_parse)
    browser = _DirectUrlBrowser()
    workflow = _workflow(tmp_path, scraper=_ExplodingScraper(), browser=browser)
    direct_url = "https://jobs.example.test/direct-role"
    result = asyncio.run(
        workflow.ainvoke(
            _state(raw_postings=[], query=f"  {direct_url}  ", quota=0, auto_fill=False),
            {"configurable": {"thread_id": "direct-url-ok"}},
        )
    )
    assert browser.read_urls == [direct_url]
    assert len(result["raw_postings"]) == 1
    assert result["raw_postings"][0]["job_url"] == direct_url
    assert result["search"] is None


def test_prepare_search_direct_url_requires_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JOB_AGENT_TEST_LANE", raising=False)
    workflow = _workflow(tmp_path, browser=None)
    with pytest.raises(ValueError, match="browser"):
        asyncio.run(
            workflow.ainvoke(
                _state(raw_postings=[], query="https://jobs.example.test/no-browser", quota=0, auto_fill=False),
                {"configurable": {"thread_id": "direct-url-no-browser"}},
            )
        )


def test_ask_single_question_emits_prompt_index_and_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from domain.application import ProfileFieldPrompt

    monkeypatch.delenv("JOB_AGENT_TEST_LANE", raising=False)
    prompts = [
        ProfileFieldPrompt(
            key="work_auth:CA", selector="#work-auth", label="Authorized to work in Canada?", field_type="select"
        ),
        ProfileFieldPrompt(
            key="salary_expectation", selector="#salary", label="Expected salary?", field_type="text"
        ),
    ]

    async def fake_fill(job: Any, candidate: Any, **kwargs: Any) -> FormFillOutcome:
        return FormFillOutcome(
            record=ApplicationRecord(
                job_url=job.job_url or "https://jobs.example.test/cedar",
                company=job.company,
                title=job.title,
            ),
            pending_profile_prompts=prompts,
        )

    _apply_match(monkeypatch)
    monkeypatch.setattr(orchestrator, "tailor_application_package", _fake_tailor(tmp_path))
    monkeypatch.setattr(orchestrator, "fill_application_with_retries", fake_fill)

    workflow = _workflow(tmp_path, browser=_Browser())
    result = asyncio.run(workflow.ainvoke(_state(), {"configurable": {"thread_id": "prompt-idx"}}))
    payload = result["__interrupt__"][0].value
    assert payload["stage"] == "collect_single_field"
    assert payload["prompt"]["key"] == "work_auth:CA"
    assert payload["prompt_index"] == 1
    assert payload["prompt_total"] == 2
