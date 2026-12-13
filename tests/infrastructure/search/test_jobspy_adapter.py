"""Offline verification of the JobSpy adapter projection, privacy and coverage."""

from __future__ import annotations

import asyncio
import multiprocessing
import threading
import time
from datetime import date
from decimal import Decimal
from multiprocessing.connection import Connection
from typing import Any

import pytest

from job_automation.infrastructure.search.jobspy_adapter import (
    ChildProcessLookupRunner,
    JobSpyAdapter,
    LookupRequest,
    LookupRows,
    _location,
    sanitize_description,
)
from job_automation.jobs.domain.models import JobCompensation, JobLocation, JobSourceKey
from job_automation.jobs.ports import SearchQuery


class _Runner:
    def __init__(self, result: LookupRows) -> None:
        self.result = result
        self.requests: list[LookupRequest] = []
        self.closed = False

    def run(self, request: LookupRequest) -> LookupRows:
        self.requests.append(request)
        return self.result

    def close(self) -> None:
        self.closed = True


def _row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": "abc123",
        "site": "indeed",
        "job_url": "https://www.indeed.com/viewjob?jk=abc123&from=serp&utm_source=feed",
        "job_url_direct": None,
        "title": "Senior Python Developer",
        "company": "Example Corp",
        "location": "Toronto, ON, Canada",
        "date_posted": date(2026, 1, 1),
        "interval": "yearly",
        "min_amount": 120000.0,
        "max_amount": 160000.0,
        "currency": "CAD",
        "salary_source": "direct_data",
        "is_remote": False,
        "description": "<p>Build APIs with <b>Python</b> and SQL.</p>",
    }
    row.update(overrides)
    return row


def _query(**overrides: object) -> SearchQuery:
    values: dict[str, object] = {
        "query_ordinal": 0,
        "title": "Python Developer",
        "country_code": "CA",
        "region": "Ontario",
        "city": "Toronto",
        "work_mode": "onsite",
        "providers": ("indeed", "linkedin"),
    }
    values.update(overrides)
    return SearchQuery.model_validate(values)


def test_projection_sanitizes_description_and_keeps_typed_compensation() -> None:
    runner = _Runner(LookupRows(rows=(_row(description="<p>Build APIs with <b>Python</b> and SQL.</p>"
                                                     " Contact hr@example.com or +1 416-555-1234."),)))
    adapter = JobSpyAdapter(runner=runner)
    result = asyncio.run(adapter.search(_query()))
    assert [item.status for item in result.coverage] == ["exhausted_supported_search"] * 2
    assert len(result.postings) == 1
    posting = result.postings[0]
    assert posting.alias.url == "https://www.indeed.com/viewjob?jk=abc123"
    assert posting.facts.title == "Senior Python Developer"
    assert posting.facts.location is not None
    assert (posting.facts.location.country_code, posting.facts.location.region) == ("CA", "ON")
    assert posting.facts.work_mode == "onsite"
    assert posting.facts.posted_on == date(2026, 1, 1)
    assert posting.facts.compensation == JobCompensation(
        currency="CAD", period="year", minimum=Decimal("120000.0"), maximum=Decimal("160000.0")
    )
    assert posting.description is not None
    assert "Build APIs with Python and SQL." in posting.description
    assert "hr@example.com" not in posting.description and "416-555-1234" not in posting.description
    assert runner.requests[0].providers == ("indeed", "linkedin")


def test_partial_errors_keep_usable_rows_and_pause_the_failing_board() -> None:
    runner = _Runner(
        LookupRows(
            rows=(_row(), _row(id="zzz999", site="linkedin", job_url="https://www.linkedin.com/jobs/view/zzz999")),
            errors={"indeed": "429 Too Many Requests"},
        )
    )
    adapter = JobSpyAdapter(runner=runner)
    result = asyncio.run(adapter.search(_query()))
    statuses = {item.provider: item.status for item in result.coverage}
    assert statuses == {"indeed": "rate_limited", "linkedin": "exhausted_supported_search"}
    assert len(result.postings) == 2


def test_timeout_and_ambiguous_stop_report_typed_coverage() -> None:
    timeout_adapter = JobSpyAdapter(runner=_Runner(LookupRows(errors={"indeed": "timeout"}, timed_out=True)))
    timed_out = asyncio.run(timeout_adapter.search(_query()))
    assert timed_out.postings == ()
    assert [item.status for item in timed_out.coverage] == ["timeout", "timeout"]

    warning_adapter = JobSpyAdapter(
        runner=_Runner(LookupRows(rows=(_row(),), warnings={"indeed": ("stopped at offset boundary",)}))
    )
    ambiguous = asyncio.run(warning_adapter.search(_query()))
    statuses = {item.provider: item.status for item in ambiguous.coverage}
    assert statuses["indeed"] == "coverage_unknown"


def test_hard_pii_and_oversize_descriptions_are_never_stored() -> None:
    assert sanitize_description("Pay details. SSN 123-45-6789.", max_bytes=1024) == (None, "needs_human")
    assert sanitize_description("x" * 512, max_bytes=64) == (None, "oversize")
    assert sanitize_description("   ", max_bytes=1024) == (None, "missing")
    adapter = JobSpyAdapter(
        runner=_Runner(LookupRows(rows=(_row(description="Applicant SSN: 123-45-6789 for verification"),)))
    )
    result = asyncio.run(adapter.search(_query()))
    assert result.postings[0].description is None
    assert result.postings[0].description_issue == "needs_human"


@pytest.mark.parametrize(
    "row",
    [
        _row(id=""),
        _row(job_url="https://www.indeed.com/viewjob?jk=other"),
        _row(job_url="https://example.com/viewjob?jk=abc123"),
        _row(site="glassdoor"),
        _row(title="   "),
    ],
)
def test_unusable_identity_or_labels_are_skipped(row: dict[str, object]) -> None:
    adapter = JobSpyAdapter(runner=_Runner(LookupRows(rows=(row,))))
    assert asyncio.run(adapter.search(_query())).postings == ()


def test_estimated_salary_and_unconfirmed_mode_stay_unknown() -> None:
    adapter = JobSpyAdapter(
        runner=_Runner(LookupRows(rows=(_row(salary_source="estimated", is_remote=None),)))
    )
    posting = asyncio.run(adapter.search(_query())).postings[0]
    assert posting.facts.compensation is None
    assert posting.facts.work_mode is None


def test_remote_scope_uses_explicit_location_country_for_eligibility() -> None:
    adapter = JobSpyAdapter(
        runner=_Runner(
            LookupRows(
                rows=(
                    _row(
                        is_remote=True,
                        location="Toronto, ON, Canada",
                        job_url="https://www.indeed.com/viewjob?jk=abc123",
                    ),
                )
            )
        )
    )
    posting = asyncio.run(adapter.search(_query(work_mode="remote"))).postings[0]
    assert posting.facts.work_mode == "remote"
    assert posting.facts.remote_country_codes == ("CA",)


def _slow_worker(connection: Connection) -> None:
    import time

    del connection
    time.sleep(30)


def _cancel_search(adapter: JobSpyAdapter) -> bool:
    async def wait() -> None:
        await adapter.search(_query())

    async def run() -> bool:
        task = asyncio.create_task(wait())
        await asyncio.sleep(0.3)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return True
        return False

    return asyncio.run(run())


def _alive(runner: ChildProcessLookupRunner) -> bool:
    process = runner._process
    return process is not None and process.is_alive()


def test_cancelled_search_stops_provider_work() -> None:
    runner = ChildProcessLookupRunner(
        worker_target=_slow_worker, context=multiprocessing.get_context("spawn")
    )
    adapter = JobSpyAdapter(runner=runner, timeout_s=30.0)
    try:
        assert _cancel_search(adapter)
        assert not _alive(runner)
    finally:
        adapter.close()


def test_provider_location_parses_country_names_aliases_and_subdivisions() -> None:
    assert _location("Toronto, ON, Canada", "CA") == JobLocation(
        country_code="CA", region="ON", city="Toronto"
    )
    assert _location("Toronto, Ontario, Canada", "CA") == JobLocation(
        country_code="CA", region="Ontario", city="Toronto"
    )
    assert _location("San Francisco, CA", "US") == JobLocation(
        country_code="US", region="CA", city="San Francisco"
    )
    assert _location("London, UK", "GB") == JobLocation(country_code="GB", region=None, city="London")
    assert _location("London, England", "GB") == JobLocation(
        country_code="GB", region="England", city="London"
    )
    assert _location("Toronto, Ontario", "CA") == JobLocation(
        country_code="CA", region="Ontario", city="Toronto"
    )
    assert _location("Austin, Texas", "US") == JobLocation(
        country_code="US", region="Texas", city="Austin"
    )
    assert _location("Toronto, ON", "CA") == JobLocation(
        country_code="CA", region="ON", city="Toronto"
    )
    assert _location("Canada", "CA") == JobLocation(country_code="CA")
    assert _location("San Francisco, CA", "CA") is None
    assert _location("Austin, TX", "CA") is None
    assert _location("Remote", "CA") is None


def test_throttle_or_verification_warning_pauses_the_board() -> None:
    rows = LookupRows(warnings={"indeed": ("429 too many requests",)})
    adapter = JobSpyAdapter(runner=_Runner(rows), timeout_s=5.0)
    try:
        result = asyncio.run(adapter.search(_query(providers=("indeed",))))
    finally:
        adapter.close()
    assert result.coverage[0].status == "rate_limited"

    rows = LookupRows(warnings={"indeed": ("unusual traffic, please verify",)})
    adapter = JobSpyAdapter(runner=_Runner(rows), timeout_s=5.0)
    try:
        result = asyncio.run(adapter.search(_query(providers=("indeed",))))
    finally:
        adapter.close()
    assert result.coverage[0].status == "needs_human"


def test_child_timeout_kills_and_reaps_the_worker() -> None:
    runner = ChildProcessLookupRunner(
        worker_target=_slow_worker, context=multiprocessing.get_context("spawn")
    )
    request = LookupRequest(
        title="Python Developer",
        country_code="CA",
        region="Ontario",
        city="Toronto",
        work_mode="onsite",
        providers=("indeed", "linkedin"),
        timeout_s=0.3,
    )
    try:
        assert runner.run(request).timed_out
        assert not _alive(runner)
    finally:
        runner.close()


def test_library_logged_ambiguous_pagination_stop_is_not_exhaustion() -> None:
    runner = _Runner(
        LookupRows(
            rows=(_row(),),
            log_warnings=(("linkedin", "empty page at start=25 (the end of the results, or throttled)"),),
        )
    )
    result = asyncio.run(JobSpyAdapter(runner=runner).search(_query()))
    statuses = {item.provider: item.status for item in result.coverage}
    assert statuses == {"indeed": "exhausted_supported_search", "linkedin": "coverage_unknown"}
    assert len(result.postings) == 1


def test_child_capture_surfaces_jobspy_warnings_and_restores_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    import logging

    import jobspy

    from job_automation.infrastructure.search.jobspy_adapter import _scrape

    class _Frame:
        attrs: dict[str, object] = {}

        def to_dict(self, orient: str) -> list[dict[str, object]]:
            del orient
            return []

    def fake_scrape(**kwargs: object) -> _Frame:
        del kwargs
        logging.getLogger("jobspy.linkedin").warning(
            "empty page at start=25 (the end of the results, or throttled)"
        )
        return _Frame()

    monkeypatch.setattr(jobspy, "scrape_jobs", fake_scrape)
    logger = logging.getLogger("jobspy")
    before = list(logger.handlers)
    payload = _scrape(
        {
            "title": "Python Developer",
            "location": "Toronto, ON, Canada",
            "country_indeed": "Canada",
            "is_remote": False,
            "providers": ["linkedin"],
        }
    )
    assert payload["log_warnings"] == [
        {"provider": "linkedin", "message": "empty page at start=25 (the end of the results, or throttled)"}
    ]
    assert logger.handlers == before


def test_jobspy_non_remote_projection_is_query_independent_for_hybrid_and_onsite() -> None:
    from job_automation.infrastructure.search.jobspy_adapter import _request_payload

    hybrid_runner = _Runner(
        LookupRows(
            rows=(
                _row(
                    id="non-remote",
                    is_remote=False,
                    job_url="https://www.indeed.com/viewjob?jk=non-remote",
                ),
                _row(id="remote", is_remote=True, job_url="https://www.indeed.com/viewjob?jk=remote"),
                _row(id="unknown", is_remote=None, job_url="https://www.indeed.com/viewjob?jk=unknown"),
            )
        )
    )
    hybrid_result = asyncio.run(JobSpyAdapter(runner=hybrid_runner).search(_query(work_mode="hybrid")))
    assert [posting.facts.work_mode for posting in hybrid_result.postings] == ["onsite", "remote", None]
    req = hybrid_runner.requests[0]
    assert (req.work_mode, req.country_code, req.region, req.city) == ("hybrid", "CA", "Ontario", "Toronto")
    assert _request_payload(req)["is_remote"] is False
    assert _request_payload(req)["location"] == "Toronto, Ontario, Canada"

    onsite_runner = _Runner(
        LookupRows(
            rows=(
                _row(
                    id="non-remote",
                    is_remote=False,
                    job_url="https://www.indeed.com/viewjob?jk=non-remote",
                ),
            )
        )
    )
    onsite_result = asyncio.run(JobSpyAdapter(runner=onsite_runner).search(_query(work_mode="onsite")))
    assert onsite_result.postings[0].facts.work_mode == "onsite"


@pytest.mark.parametrize(
    "line",
    [
        "Must pass a criminal record check before the start date.",
        "- Ability to obtain Security Clearance",
        "Offer is conditional on a drug test.",
        "Contractors provide their tax ID number at onboarding.",
        "Driver's licence and own vehicle required.",
    ],
)
def test_requirement_mentions_of_private_labels_keep_the_description(line: str) -> None:
    text = f"Build APIs with Python.\n{line}\nWork in Toronto."
    description, issue = sanitize_description(text, max_bytes=1024)
    assert issue is None
    assert description is not None and "Build APIs with Python." in description


@pytest.mark.parametrize(
    "text",
    ["Applicant date of birth: 1990-01-01", "Passport no. A1234567 on file", "SIN 123 456 789"],
)
def test_private_labels_with_identifier_values_still_need_a_human(text: str) -> None:
    assert sanitize_description(text, max_bytes=1024) == (None, "needs_human")


def test_obfuscated_hard_pii_in_title_or_company_triggers_needs_human_and_bounds() -> None:
    obfuscated_rows = (
        _row(
            id="obf-title",
            title="Engineer &amp; &#83;&#83;&#78; 123&#45;45&#45;6789",
            job_url="https://www.indeed.com/viewjob?jk=obf-title",
            description="<p>Build APIs with Python.</p>",
        ),
        _row(
            id="obf-company",
            company="<b>Date of Birth</b> Corp",
            job_url="https://www.indeed.com/viewjob?jk=obf-company",
            description="<p>Build APIs with Python.</p>",
        ),
    )
    result = asyncio.run(JobSpyAdapter(runner=_Runner(LookupRows(rows=obfuscated_rows))).search(_query()))
    assert len(result.postings) == 2
    for posting in result.postings:
        assert posting.description is None
        assert posting.description_issue == "needs_human"
    assert "123-45-6789" not in result.postings[0].facts.title
    assert "Date of Birth" not in result.postings[1].facts.company

    oversized_label_rows = (
        _row(id="long-title", title="A" * 4097, job_url="https://www.indeed.com/viewjob?jk=long-title"),
        _row(id="long-co", company="B" * 4097, job_url="https://www.indeed.com/viewjob?jk=long-co"),
    )
    assert asyncio.run(
        JobSpyAdapter(runner=_Runner(LookupRows(rows=oversized_label_rows))).search(_query())
    ).postings == ()


def test_board_url_rejects_userinfo_ports_controls_and_canonicalizes_host() -> None:
    bad_urls = (
        "https://:@www.indeed.com/viewjob?jk=abc123",
        "https://www.indeed.com:443/viewjob?jk=abc123",
        "https://www.indeed.com:8443/viewjob?jk=abc123",
        "https://www.indeed.com:/viewjob?jk=abc123",
        "https://www.indeed.com:bad/viewjob?jk=abc123",
        "https://www.indeed.com/viewjob\n?jk=abc123",
        "https://www.indeed.com/view job?jk=abc123",
        r"https://evil.com\.indeed.com/viewjob?jk=abc123",
        "https://..indeed.com/viewjob?jk=abc123",
        "https://evil%2f.indeed.com/viewjob?jk=abc123",
        "https://-bad.indeed.com/viewjob?jk=abc123",
        "https://[www.indeed.com]/viewjob?jk=abc123",
    )
    for bad_url in bad_urls:
        result = asyncio.run(
            JobSpyAdapter(runner=_Runner(LookupRows(rows=(_row(job_url=bad_url),)))).search(_query())
        )
        assert result.postings == (), bad_url

    linkedin_bad_urls = (
        r"https://evil.com\.linkedin.com/jobs/view/abc123",
        "https://lin\u212aedin.com/jobs/view/abc123",
    )
    for bad_url in linkedin_bad_urls:
        result = asyncio.run(
            JobSpyAdapter(
                runner=_Runner(LookupRows(rows=(_row(site="linkedin", job_url=bad_url),)))
            ).search(_query())
        )
        assert result.postings == (), bad_url

    upper = asyncio.run(
        JobSpyAdapter(
            runner=_Runner(LookupRows(rows=(_row(job_url="https://WWW.INDEED.COM/viewjob?jk=abc123"),)))
        ).search(_query())
    )
    assert upper.postings[0].alias.url == "https://www.indeed.com/viewjob?jk=abc123"


def test_html_sanitization_strips_long_links_lists_unclosed_scripts_and_oversized_raw() -> None:
    long_href = "https://evil.example/" + "x" * 700
    text, issue = sanitize_description(
        f'<p>Skills:</p><ul><li>Python</li><li><a href="{long_href}">Go</a></li></ul>',
        max_bytes=4096,
    )
    assert issue is None and text is not None
    assert "evil.example" not in text
    assert "- Python\n- Go" in text

    started = time.monotonic()
    unclosed, unclosed_issue = sanitize_description("Safe intro " + "<script>" * 5000, max_bytes=4096)
    assert time.monotonic() - started < 1.0
    assert unclosed == "Safe intro" and unclosed_issue is None

    assert sanitize_description("x" * 600_000, max_bytes=1024) == (None, "oversize")


class _FakeConn:
    def __init__(self, *, poll_fn: Any = None, recv_value: object = None) -> None:
        self._poll_fn = poll_fn
        self._recv_value = recv_value
        self.sent: list[object] = []
        self.closed = False

    def send(self, value: object) -> None:
        self.sent.append(value)

    def poll(self, timeout: float | None = None) -> bool:
        if self._poll_fn is not None:
            return bool(self._poll_fn(timeout))
        return True

    def recv(self) -> object:
        return self._recv_value

    def close(self) -> None:
        self.closed = True


class _FakeProcess:
    def __init__(self, *, start_fn: Any = None, alive: bool = True) -> None:
        self._start_fn = start_fn
        self._alive = alive
        self.killed = False
        self.joined = False
        self.started = False

    def start(self) -> None:
        self.started = True
        if self._start_fn is not None:
            self._start_fn(self)

    def is_alive(self) -> bool:
        return self._alive and not self.killed

    def kill(self) -> None:
        self.killed = True
        self._alive = False

    def join(self, timeout: float | None = None) -> None:
        del timeout
        self.joined = True


def _lookup_request() -> LookupRequest:
    return LookupRequest(
        title="Python Developer",
        country_code="CA",
        region="Ontario",
        city="Toronto",
        work_mode="onsite",
        providers=("indeed",),
        timeout_s=5.0,
    )


def test_cancel_during_worker_startup_kills_new_child_without_leak() -> None:
    in_start = threading.Event()
    release_start = threading.Event()
    processes: list[_FakeProcess] = []
    connections: list[_FakeConn] = []

    class _Context:
        def Pipe(self, duplex: bool = True) -> tuple[_FakeConn, _FakeConn]:
            del duplex
            parent, child = _FakeConn(), _FakeConn()
            connections.extend([parent, child])
            return parent, child

        def Process(self, target: Any, args: tuple[Any, ...], daemon: bool = True) -> _FakeProcess:
            del target, args, daemon

            def on_start(proc: _FakeProcess) -> None:
                del proc
                in_start.set()
                assert release_start.wait(timeout=5.0)

            proc = _FakeProcess(start_fn=on_start)
            processes.append(proc)
            return proc

    runner = ChildProcessLookupRunner(context=_Context())
    result_holder: list[LookupRows] = []

    def worker_call() -> None:
        result_holder.append(runner.run(_lookup_request()))

    thread = threading.Thread(target=worker_call)
    thread.start()
    assert in_start.wait(timeout=5.0)
    runner.cancel()
    release_start.set()
    thread.join(timeout=5.0)

    assert len(processes) == 1
    assert processes[0].killed and processes[0].joined
    assert connections[0].closed and connections[1].closed
    assert connections[0].sent == []
    assert not _alive(runner)
    assert result_holder[0].errors == {"indeed": "worker_terminated"}


def test_stale_cancelled_run_never_terminates_subsequent_active_child() -> None:
    run1_in_poll = threading.Event()
    release_run1_poll = threading.Event()
    processes: list[_FakeProcess] = []

    def poll1(timeout: float | None) -> bool:
        del timeout
        run1_in_poll.set()
        assert release_run1_poll.wait(timeout=5.0)
        raise OSError("pipe closed")

    ok_payload = {"ok": {"rows": [_row()], "errors": {}, "warnings": {}, "log_warnings": []}}
    conns = [
        (_FakeConn(poll_fn=poll1), _FakeConn()),
        (_FakeConn(recv_value=ok_payload), _FakeConn()),
    ]
    conn_idx = 0

    class _Context:
        def Pipe(self, duplex: bool = True) -> tuple[_FakeConn, _FakeConn]:
            nonlocal conn_idx
            del duplex
            pair = conns[conn_idx]
            conn_idx += 1
            return pair

        def Process(self, target: Any, args: tuple[Any, ...], daemon: bool = True) -> _FakeProcess:
            del target, args, daemon
            proc = _FakeProcess()
            processes.append(proc)
            return proc

    runner = ChildProcessLookupRunner(context=_Context())
    first_result: list[LookupRows] = []
    first = threading.Thread(target=lambda: first_result.append(runner.run(_lookup_request())))
    first.start()
    assert run1_in_poll.wait(timeout=5.0)

    runner.cancel()
    assert processes[0].killed

    second_result = runner.run(_lookup_request())
    assert len(second_result.rows) == 1
    assert len(processes) == 2 and not processes[1].killed and _alive(runner)

    release_run1_poll.set()
    first.join(timeout=5.0)
    assert first_result[0].errors == {"indeed": "worker_terminated"}
    assert not processes[1].killed and _alive(runner)
    runner.close()


def test_cancel_before_run_call_skips_spawning_worker() -> None:
    spawned = 0

    class _Context:
        def Pipe(self, duplex: bool = True) -> tuple[_FakeConn, _FakeConn]:
            del duplex
            raise AssertionError("Pipe should not be called")

        def Process(self, target: Any, args: tuple[Any, ...], daemon: bool = True) -> _FakeProcess:
            nonlocal spawned
            del target, args, daemon
            spawned += 1
            return _FakeProcess()

    runner = ChildProcessLookupRunner(context=_Context())
    generation = runner.begin_call()
    runner.cancel()
    result = runner.run_call(_lookup_request(), generation=generation)
    assert spawned == 0
    assert result.errors == {"indeed": "worker_terminated"}


def test_jobspy_prefixed_ids_normalize_to_canonical_board_ids() -> None:
    indeed_row = _row(
        id="in-a1b2c3d4e5",
        job_url="https://ca.indeed.com/viewjob?jk=a1b2c3d4e5",
    )
    linkedin_row = _row(
        site="linkedin",
        id="li-4123456789",
        job_url="https://www.linkedin.com/jobs/view/4123456789",
    )
    unprefixed_row = _row(
        id="abc123",
        job_url="https://www.indeed.com/viewjob?jk=abc123",
    )
    positive = asyncio.run(
        JobSpyAdapter(
            runner=_Runner(LookupRows(rows=(indeed_row, linkedin_row, unprefixed_row)))
        ).search(_query())
    )
    assert len(positive.postings) == 3
    assert positive.postings[0].alias.source == JobSourceKey(
        provider="indeed", provider_job_id="a1b2c3d4e5"
    )
    assert positive.postings[0].alias.url == "https://ca.indeed.com/viewjob?jk=a1b2c3d4e5"
    assert positive.postings[1].alias.source == JobSourceKey(
        provider="linkedin", provider_job_id="4123456789"
    )
    assert positive.postings[1].alias.url == "https://www.linkedin.com/jobs/view/4123456789"
    assert positive.postings[2].alias.source == JobSourceKey(
        provider="indeed", provider_job_id="abc123"
    )
    assert positive.postings[2].alias.url == "https://www.indeed.com/viewjob?jk=abc123"

    negative_rows = (
        _row(id="in-", job_url="https://ca.indeed.com/viewjob?jk=in-"),
        _row(id="in-", job_url="https://ca.indeed.com/viewjob?jk="),
        _row(id="in-   ", job_url="https://ca.indeed.com/viewjob?jk=in-"),
        _row(id="in-   ", job_url="https://ca.indeed.com/viewjob?jk="),
        _row(site="linkedin", id="li-", job_url="https://www.linkedin.com/jobs/view/li-"),
        _row(site="linkedin", id="li-", job_url="https://www.linkedin.com/jobs/view/"),
        _row(id="in-a1b2c3d4e5", job_url="https://ca.indeed.com/viewjob?jk=other999999"),
        _row(site="indeed", id="li-a1b2c3d4e5", job_url="https://ca.indeed.com/viewjob?jk=a1b2c3d4e5"),
        _row(
            site="linkedin",
            id="in-4123456789",
            job_url="https://www.linkedin.com/jobs/view/4123456789",
        ),
    )
    for row in negative_rows:
        result = asyncio.run(
            JobSpyAdapter(runner=_Runner(LookupRows(rows=(row,)))).search(_query())
        )
        assert result.postings == (), row


def test_linkedin_row_and_redirect_dropped() -> None:
    """S02-05."""
    rows = (
        _row(),
        _row(id="zzz999", site="linkedin", job_url="https://www.linkedin.com/jobs/view/zzz999"),
        _row(id="red111", job_url="https://www.indeed.com/viewjob?jk=red111",
             job_url_direct="https://www.linkedin.com/jobs/view/1"),
        _row(id="dir222", job_url="https://www.indeed.com/viewjob?jk=dir222",
             job_url_direct="https://careers.example.com/jobs/7?utm_source=indeed"),
    )
    result = asyncio.run(JobSpyAdapter(runner=_Runner(LookupRows(rows=rows))).search(_query(providers=("indeed",))))
    by_id = {p.alias.source.provider_job_id: p for p in result.postings}
    assert set(by_id) == {"abc123", "red111", "dir222"}
    assert by_id["abc123"].apply_url is None and by_id["red111"].apply_url is None
    assert by_id["dir222"].apply_url == "https://careers.example.com/jobs/7?utm_source=indeed"


_JK = "https://www.indeed.com/viewjob?jk="


def test_requisition_id_from_column_else_description() -> None:
    """S07-05: the provider column wins; otherwise the description's requisition label."""
    rows = (
        _row(id="a1", job_url=_JK + "a1", requisition_id="R-100", description="<p>Job ID: R-999</p>"),
        _row(id="a2", job_url=_JK + "a2", description="<p>Python role. Requisition ID: JR-2041 today.</p>"),
        _row(id="a3", job_url=_JK + "a3", description="<p>No identifier here.</p>"),
    )
    result = asyncio.run(JobSpyAdapter(runner=_Runner(LookupRows(rows=rows))).search(_query()))
    assert [p.requisition_id for p in result.postings] == ["R-100", "JR-2041", None]


def test_same_title_distinct_requisitions_two_apply_keys() -> None:
    """S07-05: same company and title, no apply URL, different requisitions stay two postings."""
    from job_automation.jobs.domain.policies import identity_fingerprint  # noqa: PLC0415

    rows = (
        _row(id="b1", job_url=_JK + "b1", description="<p>Req #A-11</p>"),
        _row(id="b2", job_url=_JK + "b2", description="<p>Req #A-12</p>"),
    )
    result = asyncio.run(JobSpyAdapter(runner=_Runner(LookupRows(rows=rows))).search(_query()))
    keys = {identity_fingerprint(p) for p in result.postings}
    assert len(keys) == 2 and None not in keys


_BLOCK_HTML = (
    "<p><strong>About</strong> us</p><h2>Requirements</h2>"
    "<ul><li>5+ years of <b>Python</b> or Go</li><li>AWS</li></ul>"
)
_BLOCK_LINES = ["About us", "Requirements", "- 5+ years of Python or Go", "- AWS"]


def test_html_description_keeps_block_lines() -> None:  # S10-01
    text, issue = sanitize_description(_BLOCK_HTML, max_bytes=4096)
    assert issue is None and text is not None
    assert [line for line in text.splitlines() if line] == _BLOCK_LINES


def test_prettified_html_description_keeps_inline_tags_on_one_line() -> None:  # S10-01
    from bs4 import BeautifulSoup

    text, issue = sanitize_description(BeautifulSoup(_BLOCK_HTML, "html.parser").prettify(), max_bytes=4096)
    assert issue is None and text is not None
    assert [line for line in text.splitlines() if line] == _BLOCK_LINES


def test_tag_free_description_keeps_its_line_breaks() -> None:  # S10-01
    assert sanitize_description("Requirements\n- Python\n- Go", max_bytes=4096) == (
        "Requirements\n- Python\n- Go",
        None,
    )


def test_scrape_requests_html_descriptions(monkeypatch: pytest.MonkeyPatch) -> None:  # S10-01
    import jobspy

    from job_automation.infrastructure.search.jobspy_adapter import _scrape

    seen: dict[str, object] = {}

    class _Frame:
        attrs: dict[str, object] = {}

        def to_dict(self, orient: str) -> list[dict[str, object]]:
            del orient
            return []

    def fake_scrape(**kwargs: object) -> _Frame:
        seen.update(kwargs)
        return _Frame()

    monkeypatch.setattr(jobspy, "scrape_jobs", fake_scrape)
    _scrape(
        {
            "title": "Python Developer",
            "location": "Toronto, ON, Canada",
            "country_indeed": "Canada",
            "is_remote": False,
            "providers": ["indeed"],
        }
    )
    assert seen["description_format"] == "html"


def test_scrape_requests_ten_with_offset(monkeypatch: pytest.MonkeyPatch) -> None:  # S11-01
    import jobspy

    from job_automation.infrastructure.search.jobspy_adapter import _request_payload, _scrape

    seen: dict[str, object] = {}

    class _Frame:
        attrs: dict[str, object] = {}

        def to_dict(self, orient: str) -> list[dict[str, object]]:
            del orient
            return []

    def fake_scrape(**kwargs: object) -> _Frame:
        seen.update(kwargs)
        return _Frame()

    monkeypatch.setattr(jobspy, "scrape_jobs", fake_scrape)
    runner = _Runner(LookupRows())
    asyncio.run(JobSpyAdapter(runner=runner).search(_query(offset=10)))
    _scrape(_request_payload(runner.requests[0]))
    assert (seen["results_wanted"], seen["offset"]) == (10, 10)


def test_settings_jobspy_defaults() -> None:
    from job_automation.entrypoints.config import AppSettings

    settings = AppSettings()
    assert (settings.jobspy_max_requests, settings.jobspy_backoff_seconds) == (3, 2.0)


def test_negative_offset_is_rejected() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _query(offset=-1)
