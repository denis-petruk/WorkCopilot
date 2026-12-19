"""Read public Greenhouse boards: the shipped catalog or a short debug list. Query and candidate data stay local."""

from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from itertools import zip_longest
from typing import Literal

import httpx
import pycountry

from job_automation.infrastructure.search.jobspy_adapter import sanitize_description
from job_automation.infrastructure.storage.board_catalog import BOARD_SLUG, shipped_boards
from job_automation.jobs.domain.models import (
    JobAlias,
    JobLocation,
    JobPostingFacts,
    JobSourceKey,
    ProviderPosting,
    SkipReason,
)
from job_automation.jobs.domain.policies import normalize_label, region_code, region_matches
from job_automation.jobs.ports import (
    CATALOG_BOARDS,
    BoardCatalogPort,
    BoardListing,
    BoardSearchResult,
    CoverageStatus,
    LookupCoverage,
    SearchQuery,
    SearchStats,
)

_API = "https://boards-api.greenhouse.io/v1/boards"
_MAX_BOARD_BYTES = 32 * 1024 * 1024
_MAX_DETAIL_BYTES = 2 * 1024 * 1024
_MAX_REQUEST_S = 30.0
_TRIES = 3  # 429/5xx only; a timeout already spent its full wait and is never retried
_BACKOFF = (1.0, 2.0)  # wait before try 2 and 3 when Retry-After is absent, negative or unparsable
_MAX_WAIT_S = 10.0
_LISTED: frozenset[CoverageStatus] = frozenset({"exhausted_supported_search", "coverage_unknown"})
_REMOTE = re.compile(r"\bremote\b", re.I)
_Issue = Literal["missing", "oversize", "incomplete", "needs_human", "deferred"]


class _TooLarge(ValueError):
    pass


def _location(raw: str, query: SearchQuery) -> JobLocation | None:
    """Accept explicit remote countries or a matching city and region, never infer Canada from a US state."""
    code = query.country_code
    country = pycountry.countries.get(alpha_2=code)
    if country is None:
        return None
    names = {normalize_label(s) for s in (code, country.name, country.alpha_3)}
    if _REMOTE.search(raw):
        place = _REMOTE.sub("", raw).strip(" ,-–—()|:/")
        if query.work_mode == "remote" and normalize_label(place) in names:
            return JobLocation(country_code=code)
        return None
    if not query.city or not query.region or query.work_mode == "remote":
        return None
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) not in (2, 3) or normalize_label(parts[0]) != normalize_label(query.city):
        return None
    if len(parts) == 3 and normalize_label(parts[2]) not in names:
        return None
    if len(parts) == 2 and not region_code(code, parts[1]):
        return None
    if not region_matches(code, query.region, parts[1]):
        return None
    return JobLocation(country_code=code, city=parts[0], region=parts[1])


def _posting(row: Mapping[str, object], query: SearchQuery, board: str, max_bytes: int) -> ProviderPosting | None:
    number, url, location = row.get("id"), row.get("absolute_url"), row.get("location")
    if type(number) is not int or number <= 0:
        raise ValueError("invalid_posting_id")
    if row.get("internal_job_id", number) is None:  # prospect post, intentionally excluded
        return None
    if not isinstance(url, str) or not isinstance(location, dict) or not isinstance(place := location.get("name"), str):
        raise ValueError("invalid_posting_shape")
    title, _ = sanitize_description(row.get("title"), max_bytes=256)
    if not title:
        raise ValueError("invalid_posting_title")
    if not (where := _location(place, query)):
        return None
    term = normalize_label(query.title)
    aliases = {"software engineer", "software developer"}
    pattern = r"software (?:engineer|developer)" if term in aliases else re.escape(term)
    if term != "*" and not re.search(r"(?<!\w)" + pattern + r"(?!\w)", normalize_label(title)):
        return None
    company, _ = sanitize_description(row.get("company_name") or board, max_bytes=256)
    if not company:
        raise ValueError("invalid_board_company")
    alias = JobAlias(
        source=JobSourceKey(provider="greenhouse", provider_job_id=f"{board}:{number}"),
        url=re.split(r"[?#]", url, maxsplit=1)[0],
    )
    description: str | None = None
    issue: _Issue | None = "deferred"  # a listing without content: describe() fetches it for survivors only
    if "content" in row:
        content = row["content"]
        description, issue = sanitize_description(
            html.unescape(content) if isinstance(content, str) else None, max_bytes=max_bytes
        )
    return ProviderPosting(
        alias=alias,
        facts=JobPostingFacts(
            title=title, company=company, location=where, work_mode=query.work_mode,
            remote_country_codes=(query.country_code,) if query.work_mode == "remote" else (),
        ),
        description=description, description_issue=issue, apply_url=alias.url,
    )


def _retry_wait(header: str | None, attempt: int) -> float:
    """Seconds before the next try: ``Retry-After`` seconds or HTTP date, capped; else the bounded backoff."""
    raw = (header or "").strip()
    if raw.isascii() and raw.isdigit():
        return min(float(raw), _MAX_WAIT_S)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return _BACKOFF[attempt - 1]
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return min(max((when - datetime.now(UTC)).total_seconds(), 0.0), _MAX_WAIT_S)


def _status(exc: BaseException) -> tuple[CoverageStatus, int | None]:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout", None
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429:
            return "rate_limited", code
        if code in (401, 403):
            return "needs_human", code
        return ("unavailable" if code >= 500 else "bad_response"), code
    if isinstance(exc, httpx.HTTPError):
        return "unavailable", None
    return "bad_response", None


class GreenhouseAdapter:
    """List each board once per adapter (run); interleave filtered postings so no board monopolizes ranking."""

    def __init__(
        self, *, timeout_s: float = 30, max_description_bytes: int = 131_072,
        page_size: int = 10, transport: httpx.AsyncBaseTransport | None = None,
        concurrency: int = 8, catalog: BoardCatalogPort | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if page_size <= 0 or timeout_s <= 0 or max_description_bytes <= 0 or concurrency <= 0:
            raise ValueError("jobs:invalid_adapter_bounds")
        self.timeout_s, self.max_bytes = min(timeout_s, _MAX_REQUEST_S), min(max_description_bytes, 131_072)
        self.page_size, self.transport, self.concurrency = page_size, transport, concurrency
        self.catalog, self.sleep = catalog, sleep
        self.last_error = ""
        self._listings: dict[str, tuple[BoardListing, tuple[object, ...]]] = {}
        self._fetched = 0
        self._snapshot: tuple[SearchQuery, tuple[ProviderPosting, ...], tuple[LookupCoverage, ...]] | None = None

    def close(self) -> None:
        self._snapshot = None

    def stats(self) -> SearchStats:
        listed = sum(listing.status in _LISTED for listing, _ in self._listings.values())
        return SearchStats(
            boards_listed=listed, boards_failed=len(self._listings) - listed, descriptions_fetched=self._fetched
        )

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self.timeout_s, follow_redirects=False, transport=self.transport)

    async def _get(self, client: httpx.AsyncClient, url: str, limit: int) -> bytes:
        """One GET with at most three tries on 429/5xx; the body is read only from a 2xx and capped at ``limit``."""
        attempt = 1
        while True:
            async with asyncio.timeout(self.timeout_s), client.stream("GET", url) as response:
                code = response.status_code
                if not (code == 429 or code >= 500) or attempt == _TRIES:
                    response.raise_for_status()
                    data = bytearray()
                    async for block in response.aiter_bytes():
                        if len(data) + len(block) > limit:
                            raise _TooLarge("too_large")
                        data.extend(block)
                    return bytes(data)
                wait = _retry_wait(response.headers.get("Retry-After"), attempt)
            await self.sleep(wait)
            attempt += 1

    async def _list(self, client: httpx.AsyncClient, gate: asyncio.Semaphore, board: str) -> BoardListing:
        async with gate:  # held across retries and their waits, so open requests never exceed the cap
            try:
                payload = json.loads(await self._get(client, f"{_API}/{board}/jobs", _MAX_BOARD_BYTES))
                if not isinstance(payload, dict) or not isinstance(jobs := payload.get("jobs"), list):
                    raise ValueError("invalid_board")
                if jobs and not any(isinstance(job, dict) and type(job.get("id")) is int for job in jobs):
                    raise ValueError("invalid_board")
            except (TimeoutError, httpx.HTTPError, ValueError, RecursionError) as exc:
                status, code = _status(exc)
                listing = BoardListing(slug=board, status=status, http_status=code)
                self._listings[board] = listing, ()
                return listing
        listing = BoardListing(slug=board, status="exhausted_supported_search", http_status=200, jobs=len(jobs))
        self._listings[board] = listing, tuple(jobs)
        return listing

    def _boards(self, value: str) -> tuple[tuple[str, ...], bool]:
        if value != CATALOG_BOARDS:
            return tuple(dict.fromkeys(value.split(","))), False
        if self.catalog is None:
            raise ValueError("jobs:board_catalog_unavailable")
        self.catalog.seed(shipped_boards())
        if not (boards := self.catalog.active()):
            raise ValueError("jobs:board_catalog_empty")
        return boards, True

    def _filter(self, query: SearchQuery, board: str) -> tuple[LookupCoverage, tuple[ProviderPosting, ...]]:
        listing, rows = self._listings[board]
        status = listing.status
        unique: dict[JobSourceKey, ProviderPosting] = {}
        for row in rows:
            if not isinstance(row, dict):
                status = "coverage_unknown"
                continue
            try:
                posting = _posting(row, query, board, self.max_bytes)
            except (ValueError, RecursionError):  # field validation, unsupported apply URL, or malformed text
                status = "coverage_unknown"
                continue
            if posting is not None:
                unique.setdefault(posting.alias.source, posting)
        coverage = LookupCoverage(query_ordinal=query.query_ordinal, provider="greenhouse", status=status)
        return coverage, tuple(unique.values())

    async def search(self, query: SearchQuery) -> BoardSearchResult:
        if not query.greenhouse_board or query.providers != ("greenhouse",):
            raise ValueError("jobs:greenhouse_board_required")
        key = query.model_copy(update={"offset": 0})
        if self._snapshot is None or self._snapshot[0] != key:
            boards, catalog_mode = self._boards(query.greenhouse_board)
            if todo := [board for board in boards if board not in self._listings]:
                gate = asyncio.Semaphore(self.concurrency)  # per call: the graph may run each call on its own loop
                async with self._client() as client:
                    listings = await asyncio.gather(*(self._list(client, gate, board) for board in todo))
                if catalog_mode and self.catalog is not None:  # a typed debug list never mutates stored state
                    self.catalog.record(listings, datetime.now(UTC))
            results = [self._filter(query, board) for board in boards]
            coverage = tuple(result[0] for result in results)
            rows = zip_longest(*(result[1] for result in results))
            postings = tuple(post for group in rows for post in group if post is not None)
            self._snapshot = key, postings, coverage
        return BoardSearchResult(
            postings=self._snapshot[1][query.offset : query.offset + self.page_size],
            coverage=self._snapshot[2],
        )

    async def describe(self, posting: ProviderPosting) -> str | SkipReason:
        """The full post for one survivor, from ``{board}:{id}`` (never a response URL); a skip reason otherwise."""
        if posting.description is not None:
            return posting.description
        if posting.description_issue in ("needs_human", "oversize"):
            return "jd_blocked"
        board, _, number = posting.alias.source.provider_job_id.rpartition(":")
        if (
            posting.description_issue != "deferred"
            or posting.alias.source.provider != "greenhouse"
            or not BOARD_SLUG.fullmatch(board)
            or not re.fullmatch(r"[1-9][0-9]{0,18}", number)
        ):
            return "jd_not_found"
        try:
            async with self._client() as client:
                payload = json.loads(await self._get(client, f"{_API}/{board}/jobs/{number}", _MAX_DETAIL_BYTES))
        except _TooLarge:
            return "jd_blocked"
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code in (401, 403):
                return "jd_blocked"
            return "jd_unavailable" if code == 429 or code >= 500 else "jd_not_found"
        except (TimeoutError, httpx.HTTPError):
            return "jd_unavailable"
        except (ValueError, RecursionError):
            return "jd_not_found"
        content = payload.get("content") if isinstance(payload, dict) else None
        text, issue = sanitize_description(
            html.unescape(content) if isinstance(content, str) else None, max_bytes=self.max_bytes
        )
        if text is None:
            return "jd_blocked" if issue in ("needs_human", "oversize") else "jd_not_found"
        self._fetched += 1
        return text
