"""Offline source inventory and discovery-contract checks."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from job_automation.entrypoints import app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.search.jobspy_adapter import JobSpyAdapter, LookupRequest, LookupRows
from job_automation.jobs.ports import SearchQuery


class _Fixture:
    def __init__(self, response: LookupRows) -> None:
        self.response = response
        self.requests: list[LookupRequest] = []

    def run(self, request: LookupRequest) -> LookupRows:
        self.requests.append(request)
        return self.response

    def close(self) -> None:
        pass


def _row(provider: str) -> dict[str, object]:
    return {
        "site": provider,
        "id": {"linkedin": "li-123", "indeed": "in-456"}[provider],
        "title": "Python Developer",
        "company": "Example Ltd.",
        "location": "Toronto, ON, Canada",
        "is_remote": False,
        "description": "<p>Build software for example customers.</p>",
        "job_url": {
            "linkedin": "https://ca.linkedin.com/jobs/view/123/?trk=tracking",
            "indeed": "https://ca.indeed.com/viewjob?jk=456&source=tracking",
        }[provider],
        "job_url_direct": {
            "linkedin": "https://www.linkedin.com/jobs/view/123",
            "indeed": "https://job-boards.greenhouse.io/example/jobs/456",
        }[provider],
    }


def test_sources_inventory_is_offline_and_does_not_claim_every_upstream_site_is_integrated(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    def block(*args: object, **kwargs: object) -> None:
        raise AssertionError("source inventory opened local state or network")

    monkeypatch.setattr("job_automation.entrypoints._job_search.AppSettings", block)
    monkeypatch.setattr("job_automation.entrypoints._job_search.build_job_search_container", block)
    assert app.main(["sources"]) == 0
    inventory = json.loads(capsys.readouterr().out)
    modes = {row["source"]: row["discovery"] for row in inventory["sources"]}
    assert modes["greenhouse"] == "public_api_start"
    assert modes["indeed"] == "legacy_cli"
    assert modes["linkedin"] == "adapter_only"
    assert all(modes[provider] == "not_integrated" for provider in (
        "zip_recruiter", "glassdoor", "google", "bayt", "naukri", "bdjobs", "hellowork", "seek",
    ))


def test_adapter_keeps_safe_board_ids_across_available_and_blocked_sources() -> None:
    fixture = _Fixture(LookupRows(
        rows=(_row("indeed"), _row("linkedin")),
        errors={"linkedin": "HTTP 403: verification needed"},
    ))
    adapter = JobSpyAdapter(runner=fixture)
    out = asyncio.run(adapter.search(SearchQuery(
        query_ordinal=4, title="Python Developer", country_code="CA", work_mode="onsite",
        providers=("indeed", "linkedin"), city="Toronto", region="ON", offset=10,
    )))
    assert [(c.provider, c.status) for c in out.coverage] == [
        ("indeed", "exhausted_supported_search"), ("linkedin", "needs_human"),
    ]
    assert [(p.alias.source.provider_job_id, p.alias.url, p.apply_url) for p in out.postings] == [
        ("456", "https://ca.indeed.com/viewjob?jk=456", "https://job-boards.greenhouse.io/example/jobs/456"),
        ("123", "https://ca.linkedin.com/jobs/view/123", None),
    ]
    assert fixture.requests[0].offset == 10 and fixture.requests[0].providers == ("indeed", "linkedin")


@pytest.mark.parametrize(
    ("lookup", "status"),
    [
        (LookupRows(rows=({"site": "indeed", "id": "in-456"},)), "coverage_unknown"),
        (LookupRows(log_warnings=(("indeed", "empty page at start; end of the results or throttled"),)),
         "coverage_unknown"),
        (LookupRows(errors={"indeed": "HTTP 403: verification required"}), "needs_human"),
        (LookupRows(errors={"indeed": "HTTP 429 too many requests"}), "rate_limited"),
    ],
)
def test_incomplete_legacy_discovery_does_not_masquerade_as_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    lookup: LookupRows, status: str,
) -> None:
    def adapter(**kwargs: object) -> JobSpyAdapter:
        return JobSpyAdapter(runner=_Fixture(lookup))

    monkeypatch.setattr(bootstrap, "JobSpyAdapter", adapter)
    ports = bootstrap.build_pipeline_ports(AppSettings(app_data_root=tmp_path), title="Python Developer", location="CA")

    async def search() -> None:  # the legacy Indeed query (unreachable from `run` since 45a; JobSpy leaves in 45a2)
        await ports.search(bootstrap._pipeline_query("Python Developer", "CA"))

    try:
        with pytest.raises(ValueError, match=f"run:search_unavailable:indeed:{status}"):
            asyncio.run(search())
        captured = capsys.readouterr().err
        assert f"indeed:{status}" in captured and "HTTP " not in captured
    finally:
        ports.close()
