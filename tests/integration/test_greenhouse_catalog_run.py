"""S45A-01 end to end: `run` without a board searches the board catalog (never Indeed), lists without content."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.infrastructure.search import greenhouse
from job_automation.infrastructure.storage.board_catalog import SQLiteBoardCatalog
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.llm import LLMRequest, LLMResult
from job_automation.skills.application.service import SkillCatalogService
from tests.support.offline import seed_candidate
from tests.support.sample_data import Recorded, sample_tailor_case

_API = "https://boards-api.greenhouse.io/v1/boards/"
_SLUGS = tuple(f"board{n:03d}" for n in range(300))


class _Model:
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        if request.schema_name == "JobModel":
            return await Recorded([{"required_skills": [{"name": "Python"}]}]).invoke(request, schema)
        if request.schema_name == "_DraftDTO":
            return await Recorded([sample_tailor_case()["responses"][0]]).invoke(request, schema)
        return await Recorded([{"letter": sample_tailor_case()["responses"][0]["letter"]}]).invoke(request, schema)


def test_run_without_board_searches_catalog_not_indeed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "data"
    for name in ("JOB_AGENT_GREENHOUSE_BOARDS", "JOB_AGENT_LLM_PROVIDER", "LLM_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(root))
    monkeypatch.setenv("JOB_AGENT_TRACE", "0")
    monkeypatch.setenv("JOB_AGENT_NVIDIA_API_KEY", "fiction-secret")
    db = SQLiteDatabase(root / "application.db")
    db.apply_migrations()
    seed_candidate(db)
    SkillCatalogService(SQLiteSkillRepository(db)).ensure_seeded()
    monkeypatch.setattr(greenhouse, "shipped_boards", lambda: _SLUGS)  # synthetic seed, not the shipped list
    listings: list[str] = []
    details: list[str] = []

    async def board(self: object, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        assert request.method == "GET" and url.startswith(_API) and "content" not in url and "?" not in url
        slug, _, rest = url.removeprefix(_API).partition("/jobs")
        if rest:  # a detail GET: "/{id}"
            details.append(url)
            return httpx.Response(200, json={"content": "&lt;p&gt;Required: Python. Build tools.&lt;/p&gt;"})
        listings.append(slug)
        index = _SLUGS.index(slug)
        rows = [
            {"id": index * 10 + n, "title": title, "company_name": f"Example {index}",
             "location": {"name": "Remote - Canada"},
             "absolute_url": f"https://job-boards.greenhouse.io/{slug}/jobs/{index * 10 + n}"}
            for n, title in ((1, "Software Engineer"), (2, "Designer"))
        ]  # fmt: skip
        return httpx.Response(200, json={"jobs": rows if index % 25 == 0 else []})

    def jobspy(*args: object, **kwargs: object) -> None:
        pytest.fail("JobSpy (Indeed) constructed for a run without a board")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", board)
    monkeypatch.setattr(bootstrap, "JobSpyAdapter", jobspy)
    monkeypatch.setattr(bootstrap, "ChromeJDPage", lambda: None)  # deferred rows use the detail GET, never a page
    monkeypatch.setattr(bootstrap, "_llm_adapter", lambda *_: _Model())
    monkeypatch.setattr(_job_search, "attach_form_stage", jobspy)

    assert app.main(["run", "--title", "Software Engineer", "--location", "CA", "--no-form"]) == 0
    report_path = Path(json.loads(capsys.readouterr().out.splitlines()[-1])["report"])
    report = json.loads(report_path.read_text())

    active = SQLiteBoardCatalog(db).active()
    assert len(active) == 300 and sorted(listings) == list(active)  # one listing GET per active board
    assert report["search"]["boards_listed"] == 300 and report["search"]["boards_failed"] == 0
    reached = {row["key"] for row in report["postings"] if row["last_step"] not in ("search", "precheck")}
    detail_ids = [url.rsplit("/", 1)[1] for url in details]
    assert len(detail_ids) == len(set(detail_ids)) == len(reached) == report["search"]["descriptions_fetched"] > 0
    assert all(int(number) % 10 == 1 for number in detail_ids)  # filtered (Designer) rows: zero detail GETs
    stored = json.loads((report_path.parent / "query.json").read_text())
    assert stored["greenhouse_board"] == "*"
    resumed = bootstrap._stored_query(report_path.parent)
    assert resumed is not None and resumed.greenhouse_board == "*" and resumed.providers == ("greenhouse",)
