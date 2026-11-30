"""Phase 3: offline end-to-end web workflow through build_web_app + ASGITransport with fake ports."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TypeVar

from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel
from support.quality_fixtures import golden_candidate, golden_delta, golden_job, golden_letter, golden_report

from application.fake_ats import FakeAtsBrowser
from application.ports import ParsedResume, UsageSnapshot
from domain.application import EmailMcpConfig, EmailSetupStatus
from domain.candidate import Candidate, CandidateInterestInference
from domain.job import Job
from domain.search import SearchQuery
from domain.tailoring import ApplicationPackage, CoverLetter, TailoringAuditReport, TailoringDelta
from presentation.composition import build_web_app

T = TypeVar("T", bound=BaseModel)

BASE = "http://127.0.0.1"
HEADERS = {"Origin": BASE, "Sec-Fetch-Site": "same-origin"}


class _FakeLLM:
    def __init__(self) -> None:
        self._calls = 0

    def model_name(self, model_env: str = "MODEL_EXTRACT") -> str:
        return "qwen3:14b"

    def check_health(self, required_models: tuple[str, ...] = ()) -> tuple[bool, str]:
        return True, "ok"

    def usage_snapshot(self) -> UsageSnapshot:
        return UsageSnapshot(calls=self._calls, prompt_tokens=self._calls * 100, completion_tokens=self._calls * 40)

    def reset_usage(self) -> None:
        self._calls = 0

    async def invoke(
        self,
        prompt: str,
        schema: type[T],
        *,
        model_env: str = "MODEL_EXTRACT",
        num_predict: int | None = None,
    ) -> T:
        self._calls += 1
        if schema is Candidate:
            return golden_candidate()  # type: ignore[return-value]
        if schema is CandidateInterestInference:
            return CandidateInterestInference(candidate_interests=["Data Analytics", "SQL"])  # type: ignore[return-value]
        if schema is SearchQuery:
            return SearchQuery(role="Data Analyst", location="Toronto, ON", country_code="CA")  # type: ignore[return-value]
        if schema is Job:
            return golden_job()  # type: ignore[return-value]
        if schema is TailoringDelta:
            return golden_delta()  # type: ignore[return-value]
        if schema is CoverLetter:
            return golden_letter()  # type: ignore[return-value]
        raise AssertionError(f"Unexpected LLM schema request: {schema}")


_SYNTHETIC_RESUME = """Jordan Lee
jordan.lee@example.test | Toronto, ON

EXPERIENCE
Data Analyst | Cedar Labs | 2022-01 - Present
- Reduced picking errors by 22% using SQL audits.
- Cut stockouts by 15% with Excel models.
- Built weekly inventory reporting and automated reorder alerts.

PROJECTS
Ops Dashboard
- Automated reorder alerts in Python, cutting stockouts by 15%.

EDUCATION
Cedar College - Diploma in Analytics

SKILLS
SQL, Python, Excel
"""


class _FakeParser:
    def parse(self, path: Path | str) -> ParsedResume:
        return ParsedResume(sha256="a" * 64, text=_SYNTHETIC_RESUME)


class _FakeScraper:
    def scrape(
        self,
        search: SearchQuery,
        *,
        sites: Sequence[str] = ("indeed", "linkedin"),
        results_wanted: int = 20,
        hours_old: int = 168,
        default_country: str = "Canada",
    ) -> list[dict[str, Any]]:
        return [
            {
                "company": "Cedar Labs",
                "title": "Data Analyst",
                "location": "Toronto, ON",
                "job_url": "https://jobs.example.test/cedar",
                "description": "Required SQL and Python. Preferred Excel.",
            }
        ]


class _FakeRenderer:
    def render_package(
        self,
        *,
        candidate: Candidate,
        job: Job,
        delta: TailoringDelta,
        output_dir: Path,
        letter: CoverLetter | None = None,
        warnings: Sequence[str] = (),
    ) -> ApplicationPackage:
        output_dir.mkdir(parents=True, exist_ok=True)
        pdf = output_dir / "resume.pdf"
        pdf.write_bytes(b"%PDF-1.4\n% synthetic tailored resume\n")
        return ApplicationPackage(
            resume_pdf=pdf,
            cover_letter_pdf=None,
            audit=TailoringAuditReport(rule_results={"one_page": True}, page_count=1, passed=True),
            quality=golden_report(),
            warnings=list(warnings),
        )


class _FakeEmailReader:
    def __init__(self, email: str) -> None:
        self._email = email

    def provider_name(self) -> str:
        return "gmail"

    def account_email(self) -> str | None:
        return self._email

    async def snapshot_inbox_state(self) -> dict[str, Any]:
        return {}

    async def wait_for_verification(self, **kwargs: Any) -> None:
        return None


class _ReadyEmailProvisioner:
    def inspect(self, email: str | None, override: EmailMcpConfig | None = None) -> EmailSetupStatus:
        return EmailSetupStatus(
            provider="gmail",
            email=email or "jordan.lee@example.test",
            ready=True,
            config=EmailMcpConfig(provider="gmail", email=email or "jordan.lee@example.test"),
        )

    def build_reader(self, config: EmailMcpConfig) -> Any:
        return _FakeEmailReader(config.email)


def test_web_composition_end_to_end_search_review_ack_and_summary(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / ".cache"
    output_root = tmp_path / "output"
    dist_dir = tmp_path / "dist"
    data_dir.mkdir()
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<!doctype html><title>job-agent</title>", encoding="utf-8")
    (data_dir / "jordan_lee_resume.txt").write_text(
        "Jordan Lee\nData Analyst\nSQL, Python, Excel\n",
        encoding="utf-8",
    )

    browser = FakeAtsBrowser("standard_form")
    app = build_web_app(
        fake_browser=browser,
        dist_dir=dist_dir,
        test_lane=True,
        data_dir=data_dir,
        cache_dir=cache_dir,
        output_root=output_root,
        llm=_FakeLLM(),
        scraper=_FakeScraper(),
        parser=_FakeParser(),
        renderer=_FakeRenderer(),
        email_provisioner=_ReadyEmailProvisioner(),
        credentials=None,
        sse_keepalive_seconds=0.05,
    )

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as client:
                preflight = await client.get("/api/preflight")
                assert preflight.status_code == 200
                assert preflight.json()["ollama"] is True
                assert preflight.json()["models"]["MODEL_EXTRACT"] == "qwen3:14b"

                resumes = await client.get("/api/resumes")
                assert resumes.status_code == 200
                items = resumes.json()
                assert len(items) == 1
                assert items[0]["filename"] == "jordan_lee_resume.txt"
                resume_id = items[0]["resume_id"]

                started = await client.post(
                    "/api/runs",
                    json={
                        "resume_id": resume_id,
                        "query": "Data Analyst Toronto",
                        "results_wanted": 5,
                        "quota": 1,
                        "auto_fill": True,
                    },
                    headers=HEADERS,
                )
                assert started.status_code == 201
                run_id = started.json()["run_id"]

                async def handle_interrupts() -> None:
                    while True:
                        snap = (await client.get(f"/api/runs/{run_id}")).json()
                        if snap["status"] == "waiting" and snap["pending"] is not None:
                            pending = snap["pending"]
                            stage = pending["stage"]
                            interrupt_id = pending["interrupt_id"]
                            seq = pending["seq"]

                            # Acknowledge the critical interrupt frame.
                            ack = await client.post(
                                f"/api/runs/{run_id}/events/ack",
                                json={"seq": seq},
                                headers=HEADERS,
                            )
                            assert ack.status_code == 204

                            if stage == "review_submission":
                                review = pending["review_submission"]
                                assert review["company"] == "Cedar Labs"
                                assert review["title"] == "Data Analyst"
                                assert review["audit"] == {"page_count": 1, "passed": True}
                                assert review["quality"]["score"] == 100
                                artifact_id = review["artifacts"]["resume"]["artifact_id"]

                                pdf_resp = await client.get(f"/api/runs/{run_id}/artifacts/{artifact_id}")
                                assert pdf_resp.status_code == 200
                                assert pdf_resp.headers["content-type"] == "application/pdf"
                                assert pdf_resp.headers["x-content-type-options"] == "nosniff"
                                assert pdf_resp.headers["cache-control"] == "no-store"
                                assert pdf_resp.content.startswith(b"%PDF-1.4")

                                # Applied without manual-submit acknowledgement must be rejected.
                                rejected = await client.post(
                                    f"/api/runs/{run_id}/interrupts/{interrupt_id}",
                                    json={"stage": "review_submission", "value": {"outcome": "applied"}},
                                    headers=HEADERS,
                                )
                                assert rejected.status_code == 422

                                # Maintenance while run is waiting must return 409.
                                conflict = await client.post("/api/maintenance/clean", headers=HEADERS)
                                assert conflict.status_code == 409

                                accepted = await client.post(
                                    f"/api/runs/{run_id}/interrupts/{interrupt_id}",
                                    json={
                                        "stage": "review_submission",
                                        "value": {"outcome": "applied", "acknowledged_manual_submit": True},
                                    },
                                    headers=HEADERS,
                                )
                                assert accepted.status_code == 204
                            elif stage == "approve_review_job":
                                approved = await client.post(
                                    f"/api/runs/{run_id}/interrupts/{interrupt_id}",
                                    json={"stage": "approve_review_job", "value": {"approved": True}},
                                    headers=HEADERS,
                                )
                                assert approved.status_code == 204
                            elif stage == "configure_email_mcp":
                                skipped = await client.post(
                                    f"/api/runs/{run_id}/interrupts/{interrupt_id}",
                                    json={"stage": "configure_email_mcp", "value": "skip"},
                                    headers=HEADERS,
                                )
                                assert skipped.status_code == 204
                        elif snap["status"] in {"done", "failed", "cancelled"}:
                            return
                        await asyncio.sleep(0.01)

                driver = asyncio.create_task(handle_interrupts())
                try:
                    # Single persistent SSE connection spans running -> waiting -> running -> done.
                    sse = await client.get(f"/api/runs/{run_id}/events")
                    assert sse.status_code == 200
                    assert sse.headers["content-type"].startswith("text/event-stream")
                    assert "event: started" in sse.text
                    assert "event: interrupt" in sse.text
                    assert "event: done" in sse.text
                finally:
                    await driver

                final = (await client.get(f"/api/runs/{run_id}")).json()
                assert final["status"] == "done"
                assert final["processed_count"] == 1
                assert final["usage"]["calls"] > 0
                assert len(final["job_summaries"]) == 1
                summary = final["job_summaries"][0]
                assert summary["company"] == "Cedar Labs"
                assert summary["title"] == "Data Analyst"
                assert summary["decision"] == "applied"
                assert summary["audit_passed"] is True
                assert summary["page_count"] == 1
                assert summary["quality_score"] == 100

                # Application record persisted in applications.json.
                applied_path = data_dir / "applications.json"
                assert applied_path.is_file()
                persisted = json.loads(applied_path.read_text(encoding="utf-8"))
                assert len(persisted) == 1

                # Idle maintenance clean & reset-candidate succeed and preserve applications.json.
                clean = await client.post("/api/maintenance/clean", headers=HEADERS)
                assert clean.status_code == 200
                assert clean.json() == {"cleaned": True, "candidate_reset": False}

                reset = await client.post("/api/maintenance/reset-candidate", headers=HEADERS)
                assert reset.status_code == 200
                assert reset.json() == {"cleaned": True, "candidate_reset": True}
                assert applied_path.is_file()
                assert len(json.loads(applied_path.read_text(encoding="utf-8"))) == 1
                assert browser.filled["#first"] == "Jordan"
                assert browser.filled["#last"] == "Lee"
                assert browser.filled["#email"] == "jordan.lee@example.test"
                assert len(browser.uploads) == 1
                assert browser.closed is True

    asyncio.run(scenario())
