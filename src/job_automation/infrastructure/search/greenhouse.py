"""Read public Greenhouse boards: the shipped catalog or a short debug list. Query and candidate data stay local."""

from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from itertools import zip_longest

import httpx

from job_automation.infrastructure.search.description import sanitize_description
from job_automation.infrastructure.search.location import open_to
from job_automation.infrastructure.storage.board_catalog import (
    BOARD_SLUG,
    active_boards,
    disable_board,
    shipped_boards,
)
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.models import ProviderPosting
from job_automation.jobs.ports import CATALOG_BOARDS, SearchQuery

_API = "https://boards-api.greenhouse.io/v1/boards"
_MAX_BYTES = 32 * 1024 * 1024
_TIMEOUT_S = 30.0
_BACKOFF_S = 2.0  # wait before the one retry of a busy server
_AT_ONCE = 8
_ERRORS = (TimeoutError, httpx.HTTPError, ValueError, RecursionError)
_HOSTED = re.compile(r"https://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/[A-Za-z0-9_-]+/jobs/")
# The hosted job page of a board with its own careers site redirects there; the embed form stays on Greenhouse.
_EMBED = "https://job-boards.greenhouse.io/embed/job_app?for={board}&token={number}"

Listings = dict[str, list[object]]  # the rows of each board that answered


def _posting(row: Mapping[str, object], query: SearchQuery, board: str) -> ProviderPosting | None:
    number, location = row.get("id"), row.get("location")
    place = location.get("name") if isinstance(location, dict) else None
    if type(number) is not int or number <= 0 or not isinstance(place, str):
        return None
    title = sanitize_description(row.get("title"), max_bytes=256)
    company = sanitize_description(row.get("company_name") or board, max_bytes=256)
    if row.get("internal_job_id", number) is None or not title or not company:  # None marks a prospect post
        return None
    if not query.plan.accepts(title) or not open_to(place, query.country_code, query.city, query.region):
        return None
    # an employer-domain link is never followed: use Greenhouse's own form for that posting
    url = str(row.get("absolute_url") or "")
    url = re.split(r"[?#]", url)[0] if _HOSTED.match(url) else _EMBED.format(board=board, number=number)
    try:
        return ProviderPosting(
            source_id=f"{board}:{number}", url=url, title=title, company=company, country=query.country_code,
            place=sanitize_description(place, max_bytes=256) or "",
        )  # fmt: skip
    except ValueError:  # the address does not belong to this board and number
        return None


class GreenhouseAdapter:
    """List each board once per search; interleave filtered postings so no board monopolizes ranking."""

    def __init__(
        self, *, page_size: int = 10, transport: httpx.AsyncBaseTransport | None = None,
        database: SQLiteDatabase | None = None, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        unhandled: Callable[[Sequence[ProviderPosting]], Sequence[ProviderPosting]] | None = None,
        listings: Listings | None = None,
    ) -> None:
        self.page_size, self.transport, self.database = page_size, transport, database
        self.sleep, self.unhandled = sleep, unhandled
        # shared by the rounds of one search: reading every board again each round got "too many requests"
        self._listings: Listings = {} if listings is None else listings

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=_TIMEOUT_S, follow_redirects=False, transport=self.transport)

    async def _get(self, client: httpx.AsyncClient, url: str) -> object:
        """One GET, retried once on 429/5xx; the body is read only from a 2xx and is capped."""
        for attempt in (1, 2):
            async with asyncio.timeout(_TIMEOUT_S), client.stream("GET", url) as response:
                busy = response.status_code == 429 or response.status_code >= 500
                if attempt == 2 or not busy:
                    response.raise_for_status()
                    data = bytearray()
                    async for block in response.aiter_bytes():
                        data.extend(block)
                        if len(data) > _MAX_BYTES:
                            raise ValueError("too_large")
                    return json.loads(data)
            await self.sleep(_BACKOFF_S)
        raise AssertionError("unreachable")

    async def _list(self, client: httpx.AsyncClient, gate: asyncio.Semaphore, board: str) -> None:
        async with gate:  # held across the retry and its wait, so open requests never exceed the cap
            try:
                payload = await self._get(client, f"{_API}/{board}/jobs")
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404 and self.database is not None:
                    disable_board(self.database, board)
                return
            except _ERRORS:
                return
        if isinstance(payload, dict) and isinstance(jobs := payload.get("jobs"), list):
            self._listings[board] = jobs

    def _boards(self, value: str) -> Sequence[str]:
        if value != CATALOG_BOARDS:
            return tuple(dict.fromkeys(value.split(",")))
        if self.database is None:
            raise ValueError("jobs:board_catalog_unavailable")
        return active_boards(self.database, shipped_boards())

    async def search(self, query: SearchQuery) -> tuple[ProviderPosting, ...]:
        """One page of unhandled postings; finding nothing because boards failed is an error."""
        boards = self._boards(query.greenhouse_board)
        gate = asyncio.Semaphore(_AT_ONCE)  # per call: the graph may run each call on its own loop
        async with self._client() as client:
            await asyncio.gather(*(self._list(client, gate, board) for board in boards if board not in self._listings))
        columns = []
        for board in boards:
            rows = self._listings.get(board, [])
            posts = (_posting(row, query, board) for row in rows if isinstance(row, dict))
            columns.append(list({post.source_id: post for post in posts if post is not None}.values()))
        found = [post for group in zip_longest(*columns) for post in group if post is not None]
        if not found and any(board not in self._listings for board in boards):
            raise ValueError("run:greenhouse_search_failed")
        # handled postings leave before the page is cut
        fresh = found if self.unhandled is None else self.unhandled(found)
        return tuple(fresh[: self.page_size])

    async def describe(self, posting: ProviderPosting) -> str:
        """The full post for one survivor, from ``{board}:{id}`` (never a response URL); an error says why not."""
        board, _, number = posting.source_id.rpartition(":")
        if not BOARD_SLUG.fullmatch(board) or not re.fullmatch(r"[1-9][0-9]{0,18}", number):
            raise ValueError("jd_not_found")
        try:
            async with self._client() as client:
                payload = await self._get(client, f"{_API}/{board}/jobs/{number}")
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            raise ValueError("jd_unavailable" if code == 429 or code >= 500 else "jd_not_found") from None
        except (TimeoutError, httpx.HTTPError):
            raise ValueError("jd_unavailable") from None
        except (ValueError, RecursionError):
            raise ValueError("jd_not_found") from None
        content = payload.get("content") if isinstance(payload, dict) else None
        raw = html.unescape(content) if isinstance(content, str) else None
        if not (text := sanitize_description(raw, max_bytes=131_072)):
            raise ValueError("jd_not_found")
        return text
