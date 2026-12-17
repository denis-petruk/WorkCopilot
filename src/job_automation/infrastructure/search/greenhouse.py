"""Read a bounded set of public Greenhouse boards. Query and candidate data stay local."""

from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import Mapping
from itertools import zip_longest

import httpx
import pycountry

from job_automation.infrastructure.search.jobspy_adapter import CoverageStatus, sanitize_description
from job_automation.jobs.domain.models import JobAlias, JobLocation, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.jobs.domain.policies import normalize_label, region_code, region_matches
from job_automation.jobs.ports import BoardSearchResult, LookupCoverage, SearchQuery

_MAX_BOARD_BYTES = 32 * 1024 * 1024
_REMOTE = re.compile(r"\bremote\b", re.I)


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
    content = row.get("content")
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


class GreenhouseAdapter:
    """Fetch each board once; interleave filtered postings so the largest board cannot monopolize ranking."""

    def __init__(
        self, *, timeout_s: float = 30, max_description_bytes: int = 131_072,
        page_size: int = 10, transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if page_size <= 0 or timeout_s <= 0 or max_description_bytes <= 0:
            raise ValueError("jobs:invalid_adapter_bounds")
        self.timeout_s, self.max_bytes = timeout_s, min(max_description_bytes, 131_072)
        self.page_size, self.transport = page_size, transport
        self.last_error = ""
        self._snapshot: tuple[SearchQuery, tuple[ProviderPosting, ...], tuple[LookupCoverage, ...]] | None = None

    def close(self) -> None:
        self._snapshot = None

    async def _fetch(self, board: str) -> list[object]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
        data = bytearray()
        async with asyncio.timeout(self.timeout_s), httpx.AsyncClient(
            timeout=self.timeout_s, follow_redirects=False, transport=self.transport
        ) as client, client.stream("GET", url) as response:
            response.raise_for_status()
            async for block in response.aiter_bytes():
                if len(data) + len(block) > _MAX_BOARD_BYTES:
                    raise ValueError("board_too_large")
                data.extend(block)
        payload = json.loads(data)
        if not isinstance(payload, dict) or not isinstance(jobs := payload.get("jobs"), list):
            raise ValueError("invalid_board")
        if jobs and not any(isinstance(job, dict) and type(job.get("id")) is int for job in jobs):
            raise ValueError("invalid_board")
        return jobs

    async def _board(self, query: SearchQuery, board: str) -> tuple[LookupCoverage, tuple[ProviderPosting, ...]]:
        status: CoverageStatus = "exhausted_supported_search"
        unique: dict[JobSourceKey, ProviderPosting] = {}
        try:
            for row in await self._fetch(board):
                if not isinstance(row, dict):
                    status = "coverage_unknown"
                    continue
                try:
                    posting = _posting(row, query, board, self.max_bytes)
                except ValueError:  # field validation, unsupported apply URL, or malformed text
                    status = "coverage_unknown"
                    continue
                if posting is not None:
                    unique.setdefault(posting.alias.source, posting)
        except (TimeoutError, httpx.TimeoutException):
            status = "timeout"
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code == 429:
                status = "rate_limited"
            elif code in (401, 403):
                status = "needs_human"
            else:
                status = "unavailable" if code >= 500 else "bad_response"
        except httpx.HTTPError:
            status = "unavailable"
        except (ValueError, RecursionError):
            status = "bad_response"
        coverage = LookupCoverage(query_ordinal=query.query_ordinal, provider="greenhouse", status=status)
        return coverage, tuple(unique.values())

    async def search(self, query: SearchQuery) -> BoardSearchResult:
        if not query.greenhouse_board or query.providers != ("greenhouse",):
            raise ValueError("jobs:greenhouse_board_required")
        key = query.model_copy(update={"offset": 0})
        if self._snapshot is None or self._snapshot[0] != key:
            boards = tuple(dict.fromkeys(query.greenhouse_board.split(",")))
            results = await asyncio.gather(*(self._board(query, board) for board in boards))
            coverage = tuple(result[0] for result in results)
            rows = zip_longest(*(result[1] for result in results))
            postings = tuple(post for group in rows for post in group if post is not None)
            self._snapshot = key, postings, coverage
        return BoardSearchResult(
            postings=self._snapshot[1][query.offset : query.offset + self.page_size],
            coverage=self._snapshot[2],
        )
