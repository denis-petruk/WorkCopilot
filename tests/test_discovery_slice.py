# ruff: noqa
"""Moved verbatim from tests/test_pipeline.py (phase 31); shared preamble injected."""

from support import pipeline_preamble as _pipeline

globals().update({name: value for name, value in vars(_pipeline).items() if not name.startswith("__")})

def test_query_parser_uses_architecture_token_budget() -> None:
    from application.discovery import parse_search_query

    class CapturingLLM:
        async def invoke(self, prompt: str, schema: Any, **kwargs: Any) -> SearchQuery:
            assert kwargs == {"model_env": "MODEL_EXTRACT", "num_predict": 256}
            return SearchQuery(role="Engineer")

    result = asyncio.run(parse_search_query("Engineer", llm=CapturingLLM()))
    assert result.role == "Engineer"

@pytest.mark.parametrize(
    ("query", "posting_title", "expected"),
    [
        (
            SearchQuery(role="Registered Nurse", domain_keywords=["RN", "Nursing"], seniority="Entry"),
            "Staff Nurse - Acute Care",
            True,
        ),
        (
            SearchQuery(role="Accountant", domain_keywords=["Accounting", "GAAP"], seniority="Junior"),
            "Staff Accountant",
            True,
        ),
        (
            SearchQuery(role="Landscape Architect", domain_keywords=["Landscape Architecture"], seniority="Junior"),
            "Junior Landscape Architect",
            True,
        ),
        (
            SearchQuery(role="Software Engineer", domain_keywords=["Backend", "Python"], seniority="Junior"),
            "Staff Software Engineer",
            False,
        ),
        (
            SearchQuery(role="Electrician", domain_keywords=["Electrical", "Wiring"], seniority="Junior"),
            "2nd Year Apprentice Electrician",
            True,
        ),
        (
            SearchQuery(role="Loan Officer", domain_keywords=["Mortgage", "Lending"], seniority="Mid"),
            "Campus Safety Officer",
            False,
        ),
    ],
)
def test_cross_profession_search_filtering(query: SearchQuery, posting_title: str, expected: bool) -> None:
    assert query.matches_posting(posting_title) is expected


@pytest.mark.browser
def test_location_search_field_extraction_matching_and_combobox_autofill() -> None:
    from playwright.async_api import async_playwright

    from infrastructure.playwright_driver import PlaywrightFormDriver

    cand = _SAMPLE_CANDIDATE.model_copy(
        update={
            "location": Location(city="Toronto", province="ON", country_code="CA", postal_code="M5V 2T6"),
        }
    )

    for lbl in ("Location*", "Current Location*", "Location (City)", "Search location", "City, Province*"):
        ans = match_standard_field(FormField(selector="#loc", label=lbl, field_type="text", required=True), cand)
        assert ans is not None and ans.value == "Toronto", f"Expected city for label {lbl!r}"

    sel_ans = match_standard_field(
        FormField(
            selector="#loc-sel",
            label="Location*",
            field_type="select",
            options=["Vancouver, BC", "Toronto, ON"],
            required=True,
        ),
        cand,
    )
    assert sel_ans is not None and sel_ans.value == "Toronto, ON"
    assert (
        match_standard_field(
        FormField(selector="#reloc", label="Are you willing to relocate?", field_type="text"), cand
        )
        is None
    )

    html = """
    <html><body>
      <header><input id="nav-search" type="search" placeholder="Search jobs" /></header>
      <div role="search"><input id="site-search" type="search" aria-label="Search" /></div>
      <form>
        <div class="field">
          <label>Location*</label>
          <div class="search-box">
            <input
              id="loc-search"
              type="search"
              role="combobox"
              aria-haspopup="listbox"
              aria-autocomplete="list"
              placeholder="Start typing..."
              required
            />
            <ul id="loc-listbox" role="listbox" style="display:none">
              <li role="option" data-val="Vancouver, BC, Canada">Vancouver, BC, Canada</li>
              <li role="option" data-val="Toronto, ON, Canada">Toronto, ON, Canada</li>
            </ul>
          </div>
        </div>
        <div class="field">
          <label for="loc-plain">Current Location</label>
          <input id="loc-plain" type="search" placeholder="Search..." />
        </div>
      </form>
      <script>
        const input = document.getElementById("loc-search");
        const list = document.getElementById("loc-listbox");
        input.addEventListener("input", () => {
          list.style.display = input.value.trim().length >= 2 ? "block" : "none";
        });
        list.querySelectorAll('[role="option"]').forEach((opt) => {
          opt.addEventListener("click", () => {
            input.value = opt.getAttribute("data-val");
            list.style.display = "none";
          });
        });
      </script>
    </body></html>
    """

    async def _run() -> None:
        async with async_playwright() as pw:
            browser = await _launch_headless_chromium(pw)
            page = await browser.new_page()
            await page.set_content(html)

            drv = PlaywrightFormDriver(headless=True)
            drv.page = page

            fields = await drv.extract_fields()
            assert [(f.selector, f.label, f.field_type, f.required) for f in fields] == [
                ("#loc-search", "Location*", "text", True),
                ("#loc-plain", "Current Location", "text", False),
            ]

            ans_combo = match_standard_field(fields[0], cand)
            ans_plain = match_standard_field(fields[1], cand)
            assert ans_combo is not None and ans_combo.value == "Toronto"
            assert ans_plain is not None and ans_plain.value == "Toronto"

            await drv.fill(fields[0].selector, ans_combo.value)
            await drv.fill(fields[1].selector, ans_plain.value)

            values = await page.evaluate(
                "() => [document.getElementById('loc-search').value, document.getElementById('loc-plain').value]"
            )
            assert values == ["Toronto, ON, Canada", "Toronto"]
            await browser.close()

    asyncio.run(_run())


def test_phase3_jobspy_scraper_per_site_isolation() -> None:
    import pandas as pd

    from infrastructure.jobspy_scraper import JobSpyScraper

    calls: list[list[str]] = []

    def _fake_scrape(**kwargs: Any) -> Any:
        site_name = kwargs["site_name"]
        calls.append(list(site_name))
        if site_name == ["linkedin"]:
            raise RuntimeError("429 Too Many Requests")
        return pd.DataFrame(
            [
                {
                    "id": "ind-1",
                    "site": "indeed",
                    "title": "Python Engineer",
                    "company": "NorthStar",
                    "location": "Toronto, ON",
                    "job_url": "https://indeed.test/1",
                    "description": "Build Python services.",
                }
            ]
        )

    scraper = JobSpyScraper(scrape_fn=_fake_scrape)
    results = scraper.scrape(
        SearchQuery(role="Python Engineer", location="Toronto, ON", country_code="CA"),
        sites=("linkedin", "indeed"),
    )
    assert calls == [["linkedin"], ["indeed"]]
    assert len(results) == 1
    assert results[0]["site"] == "indeed"
    assert results[0]["title"] == "Python Engineer"


def test_phase2_cleanse_and_rank_jobs_dedupes_filters_and_sorts() -> None:
    from collections import deque

    from application.discovery import cleanse_and_rank_jobs

    cand = _SAMPLE_CANDIDATE
    applied_store = _FakeApplicationStore()
    applied_store.save(
        ApplicationRecord(
            job_url="https://jobs.example.test/applied-1",
            company="OldCo",
            title="Operations Analyst",
            status="applied",
        )
    )
    skipped_store = _FakeSkippedStore()
    skipped_store.save(
        record=SkippedJob(
            canonical_url="https://jobs.example.test/already-skipped",
            reason="obvious_miss",
            detail="Previously skipped",
        )
    )

    search = SearchQuery(role="Operations Analyst", domain_keywords=["Operations", "SQL", "Python"], seniority="Mid")
    postings = [
        {
            "site": "indeed",
            "title": "Operations Analyst",
            "company": "OldCo",
            "job_url": "https://jobs.example.test/applied-1?utm_source=indeed",
            "description": "SQL and Python analyst.",
        },
        {
            "site": "indeed",
            "title": "Operations Analyst",
            "company": "SkipCo",
            "job_url": "https://jobs.example.test/already-skipped",
            "description": "SQL and Python analyst.",
        },
        {
            "site": "linkedin",
            "title": "Operations Analyst",
            "company": "Prairie Freight Co.",
            "location": "Calgary, AB",
            "job_url": "https://jobs.example.test/prairie-li",
            "description": "SQL and Python reporting.",
        },
        {
            "site": "indeed",
            "title": "Operations Analyst",
            "company": "Prairie Freight Co.",
            "location": "Calgary, AB, CA",
            "job_url": "https://jobs.example.test/prairie-in",
            "description": "SQL and Python reporting.",
        },
        {
            "site": "indeed",
            "title": "Senior Staff Surgeon",
            "company": "HospitalCo",
            "location": "Calgary, AB",
            "job_url": "https://jobs.example.test/miss-query",
            "description": "Perform surgery.",
        },
        {
            "site": "indeed",
            "title": "Operations Analyst",
            "company": "Alpha Logistics",
            "location": "Calgary, AB",
            "job_url": "https://jobs.example.test/alpha",
            "description": "Requires SQL and Python.",
        },
    ]

    queue = cleanse_and_rank_jobs(
        postings=postings,
        candidate=cand,
        applied_store=applied_store,
        skipped_store=skipped_store,
        search=search,
    )
    assert isinstance(queue, deque)
    assert [item.canonical_url for item in queue] == [
        "https://jobs.example.test/alpha",
        "https://jobs.example.test/prairie-in",
    ]
    assert queue[0].fit_score >= queue[1].fit_score
    assert skipped_store.get_by_url(url="https://jobs.example.test/prairie-li").reason == "duplicate"  # type: ignore[union-attr]
    assert skipped_store.get_by_url(url="https://jobs.example.test/miss-query").reason == "obvious_miss"  # type: ignore[union-attr]


def test_proper_search_empty_query_uses_candidate_defaults_and_scrapes(tmp_path: Path) -> None:
    """When query is empty and raw_postings is empty, prepare_search parses defaults and scrapes."""
    from langgraph.checkpoint.memory import MemorySaver

    from application.orchestrator import ProperSearchState, build_default_serde, build_proper_search_workflow

    cand = _SAMPLE_CANDIDATE.model_copy(update={"email": "alex@example.test", "phone_number": "416-555-0100"})
    inferred_query = SearchQuery(role="Operations Analyst", location="Toronto, ON")
    scraped_posting = {
        "title": "Operations Analyst",
        "company": "Prairie Freight Co.",
        "location": "Toronto, ON",
        "job_url": "https://jobs.example.test/ops-1",
        "description": "Python and SQL operations role.",
    }

    class _FakeLLM:
        def usage_snapshot(self) -> UsageSnapshot:
            return UsageSnapshot()

        def reset_usage(self) -> None:
            return None

        async def invoke(self, prompt: str, schema: Any, **_: Any) -> Any:
            if schema is SearchQuery:
                return inferred_query
            raise AssertionError(f"Unexpected schema: {schema}")

    class _RecordingScraper:
        def __init__(self) -> None:
            self.queries: list[SearchQuery] = []

        def scrape(self, query: SearchQuery, *, results_wanted: int = 10) -> list[dict[str, Any]]:
            self.queries.append(query)
            return [scraped_posting]

    class _FakeApplied:
        def get_by_url(self, url: str) -> Any:
            return None

        def save(self, record: Any) -> None:
            pass

        def applied_urls(self) -> frozenset[str]:
            return frozenset()

        def applied_fingerprints(self) -> frozenset[tuple[str, str, str]]:
            return frozenset()

    class _FakeSkipped:
        def get_by_url(self, *, url: str) -> Any:
            return None

        def save(self, *, record: Any) -> None:
            pass

    class _DummyParser:
        def parse(self, path: Any) -> Any:
            raise AssertionError("Should not parse")

    class _DummyRenderer:
        def render_package(self, **_: Any) -> Any:
            raise AssertionError("Should not render")

    scraper = _RecordingScraper()
    workflow = build_proper_search_workflow(
        parser=_DummyParser(),
        llm=_FakeLLM(),
        scraper=scraper,
        package_renderer=_DummyRenderer(),
        applied_store=_FakeApplied(),
        skipped_store=_FakeSkipped(),
        checkpointer=MemorySaver(serde=build_default_serde()),
    )
    config = {"configurable": {"thread_id": "empty-query-scrape"}}
    result = asyncio.run(
        workflow.ainvoke(
            ProperSearchState(candidate=cand, query="", output_dir=str(tmp_path / "out")),
            config=config,
        )
    )
    assert len(scraper.queries) == 1
    assert len(result["raw_postings"]) == 1
    assert result["search"].role == "Operations Analyst"

