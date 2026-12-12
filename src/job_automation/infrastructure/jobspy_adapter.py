"""Bounded JobSpy discovery behind the typed search port.

Blocking scraping runs in a reusable spawn child so a lookup deadline can kill
and reap it without leaving provider work behind. The child returns JSON-safe
records plus per-board errors and warnings; all projection, privacy checks and
domain validation happen in this process.
"""

from __future__ import annotations

import asyncio
import html
import logging
import math
import multiprocessing
import re
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from multiprocessing.connection import Connection
from typing import Any, Literal, Protocol, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pycountry
from pydantic import ValidationError

from job_automation.candidate.privacy import extract_and_scrub_local_pii, has_identifier_value, redact_hard_pii
from job_automation.jobs.contracts import BoardSearchResult, LookupCoverage, SearchQuery
from job_automation.jobs.models import (
    JobAlias,
    JobCompensation,
    JobLocation,
    JobPostingFacts,
    JobSourceKey,
    ProviderPosting,
)
from job_automation.shared.errors import error_text

Provider = Literal["indeed", "linkedin"]
PayPeriod = Literal["hour", "day", "week", "month", "year"]
WorkMode = Literal["onsite", "hybrid", "remote"]
DescriptionIssue = Literal["missing", "oversize", "incomplete", "needs_human"]
CoverageStatus = Literal[
    "exhausted_supported_search",
    "timeout",
    "rate_limited",
    "needs_human",
    "unavailable",
    "bad_response",
    "coverage_unknown",
]
_ROW_KEYS = (
    "id", "site", "job_url", "job_url_direct", "title", "company", "location",
    "date_posted", "interval", "min_amount", "max_amount", "currency", "salary_source",
    "is_remote", "description", "requisition_id",
)
_INTERVALS: dict[str, PayPeriod] = {
    "hourly": "hour",
    "daily": "day",
    "weekly": "week",
    "monthly": "month",
    "yearly": "year",
}
_JOBSPY_ID_PREFIXES: dict[Provider, str] = {"indeed": "in-", "linkedin": "li-"}
_REQUISITION = re.compile(r"(?:requisition|req|job)\s*(?:id|#|number|no\.?)\W{0,3}([A-Z0-9][A-Z0-9-]{2,})", re.I)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_URL_FORBIDDEN = re.compile(r"[\x00-\x20\x7f-\x9f\s\\]")
_ASCII_DNS_HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+"
)
_MAX_RAW_LABEL_BYTES = 4_096
_MIN_RAW_DESCRIPTION_BYTES = 524_288
_HIDDEN_OPEN = re.compile(r"<\s*(script|style)\b[^<>]*>", re.IGNORECASE)
_HIDDEN_CLOSE = {
    "script": re.compile(r"<\s*/\s*script\s*>", re.IGNORECASE),
    "style": re.compile(r"<\s*/\s*style\s*>", re.IGNORECASE),
}
_BREAK_TAG = re.compile(r"<\s*/?\s*(?:br|p|div|tr|h[1-6]|ul|ol)\b[^<>]*>", re.IGNORECASE)
_LIST_TAG = re.compile(r"<\s*li\b[^<>]*>", re.IGNORECASE)
_HTML_TAG = re.compile(r"<[^<>]+>")
_MARKDOWN_LINK = re.compile(r"!?\[([^\]]{0,512})\]\(([^()\s]{0,2048})\)")
_RATE_LIMIT = ("429", "rate limit", "rate-limit", "too many requests", "throttl")
_NEEDS_HUMAN = ("captcha", "verif", "login", "sign in", "auth", "blocked", "unusual traffic")
_TRUNCATED = ("truncat", "offset", "boundary", "limit reached", "partial")
# JobSpy stops pagination on an empty page without distinguishing completion
# from throttling; that message is only emitted through the library logger.
_AMBIGUOUS_STOP = ("empty page at start", "the end of the results", "or throttled")


@dataclass(frozen=True, slots=True)
class LookupRequest:
    title: str
    country_code: str
    region: str | None
    city: str | None
    work_mode: Literal["onsite", "hybrid", "remote"]
    providers: tuple[Provider, ...]
    timeout_s: float
    offset: int = 0


@dataclass(frozen=True, slots=True)
class LookupRows:
    rows: tuple[Mapping[str, object], ...] = ()
    errors: Mapping[str, str] | None = None
    warnings: Mapping[str, tuple[str, ...]] | None = None
    log_warnings: tuple[tuple[str | None, str], ...] = ()
    timed_out: bool = False


class LookupRunner(Protocol):
    """Blocking scrape transport; the default spawns a killable child process."""

    def run(self, request: LookupRequest) -> LookupRows: ...

    def close(self) -> None: ...


def _country_name(country_code: str) -> str:
    country = pycountry.countries.get(alpha_2=country_code.upper())
    name = getattr(country, "name", None)
    return str(name) if country is not None and name else country_code


_COUNTRY_ALIASES = {
    "uk": "GB",
    "u.k.": "GB",
    "great britain": "GB",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "northern ireland": "GB",
    "usa": "US",
    "u.s.": "US",
    "u.s.a.": "US",
    "united states of america": "US",
}


def _country_code(value: str) -> str | None:
    text = value.strip()
    if not text:
        return None
    alias = _COUNTRY_ALIASES.get(text.casefold())
    if alias is not None:
        return alias
    if len(text) == 2:
        country = pycountry.countries.get(alpha_2=text.upper())
    else:
        try:
            country = pycountry.countries.lookup(text)
        except LookupError:
            return None
    code = getattr(country, "alpha_2", None)
    return code if isinstance(code, str) else None


_SUBDIVISION_NAMES: dict[tuple[str, str], str] | None = None


def _subdivision_names() -> dict[tuple[str, str], str]:
    """Lazy country/subdivision index by code suffix and English name."""
    global _SUBDIVISION_NAMES
    if _SUBDIVISION_NAMES is None:
        table: dict[tuple[str, str], str] = {}
        for subdivision in cast(Any, pycountry.subdivisions):
            code = getattr(subdivision, "code", None)
            name = getattr(subdivision, "name", None)
            if not isinstance(code, str) or not isinstance(name, str) or "-" not in code:
                continue
            country, suffix = code.split("-", 1)
            table[(country, suffix.casefold())] = code
            table[(country, name.casefold())] = code
        _SUBDIVISION_NAMES = table
    return _SUBDIVISION_NAMES


def _is_subdivision(country_code: str, token: str) -> bool:
    return (country_code.upper(), token.strip().casefold()) in _subdivision_names()


def _request_payload(request: LookupRequest) -> dict[str, object]:
    if request.work_mode == "remote":
        location = _country_name(request.country_code)
    else:
        parts = [part for part in (request.city, request.region, _country_name(request.country_code)) if part]
        location = ", ".join(parts)
    return {
        "title": request.title,
        "location": location,
        "country_indeed": _country_name(request.country_code),
        "is_remote": request.work_mode == "remote",
        "providers": list(request.providers),
        "offset": request.offset,
    }


def _jsonable(value: object) -> object:
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value)
    return text if text else None


class _WarningCapture(logging.Handler):
    """Collect JobSpy library warnings without printing or persisting them."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.records: list[tuple[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.records.append((record.name, record.getMessage()))
        except Exception:
            return


def _scrape(payload: dict[str, object]) -> dict[str, object]:
    """Child-side blocking scrape; imports the pinned library lazily."""
    from jobspy import scrape_jobs

    providers, offset = payload["providers"], payload.get("offset", 0)
    assert isinstance(providers, list) and isinstance(offset, int)
    logger = logging.getLogger("jobspy")
    capture = _WarningCapture()
    saved_handlers, saved_propagate, saved_level = (
        list(logger.handlers),
        logger.propagate,
        logger.level,
    )
    logger.handlers = [capture]
    logger.propagate = False
    logger.setLevel(logging.WARNING)
    try:
        frame = scrape_jobs(
            site_name=[str(provider) for provider in providers],
            search_term=str(payload["title"]),
            location=str(payload["location"]),
            is_remote=bool(payload["is_remote"]),
            results_wanted=10,
            offset=offset,
            fetch_description=True,
            enforce_annual_salary=False,
            description_format="html",
            country_indeed=str(payload["country_indeed"]),
            verbose=None,
        )
    finally:
        captured = capture.records
        logger.handlers = saved_handlers
        logger.propagate = saved_propagate
        logger.setLevel(saved_level)
    attrs: object = getattr(frame, "attrs", None)
    metadata = attrs if isinstance(attrs, dict) else {}
    rows = [
        {key: _jsonable(record.get(key)) for key in _ROW_KEYS}
        for record in frame.to_dict(orient="records")
    ]
    errors: object = metadata.get("errors") or {}
    warnings: object = metadata.get("warnings") or {}

    def texts(value: object) -> list[str]:
        if isinstance(value, Mapping):
            return [str(item) for item in value.values() if item]
        if isinstance(value, list | tuple):
            return [str(item) for item in value if item]
        return [str(value)] if value else []

    def logger_provider(name: str) -> str | None:
        suffix = name.rsplit(".", 1)[-1].casefold()
        return suffix if suffix in ("indeed", "linkedin") else None

    return {
        "rows": rows,
        "errors": {
            str(site): "; ".join(texts(error))
            for site, error in (errors.items() if isinstance(errors, Mapping) else ())
        },
        "warnings": {
            str(site): texts(items)
            for site, items in (warnings.items() if isinstance(warnings, Mapping) else ())
        },
        "log_warnings": [
            {"provider": logger_provider(name), "message": message}
            for name, message in captured
        ],
    }


def _worker_main(connection: Connection) -> None:
    while True:
        try:
            payload = connection.recv()
        except (EOFError, OSError):
            return
        if payload is None:
            return
        try:
            connection.send({"ok": _scrape(payload)})
        except Exception as exc:
            connection.send({"error": type(exc).__name__})


def _kill_and_reap(process: Any, connection: Connection | None) -> None:
    if connection is not None:
        try:
            connection.close()
        except OSError:
            pass
    if process is not None:
        try:
            if process.is_alive():
                process.kill()
            process.join(5)
        except (OSError, ValueError):
            pass


class ChildProcessLookupRunner:
    """One reusable spawn child per search; a deadline kills and reaps it."""

    def __init__(
        self,
        *,
        worker_target: Callable[[Connection], None] = _worker_main,
        context: Any = None,
    ) -> None:
        self._worker_target = worker_target
        self._context: Any = context if context is not None else multiprocessing.get_context("spawn")
        self._lock = threading.Lock()
        self._process: Any = None
        self._connection: Connection | None = None
        self._generation = 0
        self._worker_generation = 0

    def begin_call(self) -> int:
        with self._lock:
            return self._generation

    def _is_cancelled(self, expected_generation: int) -> bool:
        with self._lock:
            return self._generation != expected_generation

    def _ensure_worker(self, expected_generation: int) -> tuple[Any, Connection] | None:
        old_process: Any = None
        old_connection: Connection | None = None
        with self._lock:
            if self._generation != expected_generation:
                return None
            if self._process is not None and self._process.is_alive() and self._connection is not None:
                return self._process, self._connection
            old_process, self._process = self._process, None
            old_connection, self._connection = self._connection, None
        _kill_and_reap(old_process, old_connection)

        parent, child = self._context.Pipe(duplex=True)
        parent, child = cast(Connection, parent), cast(Connection, child)
        process = self._context.Process(target=self._worker_target, args=(child,), daemon=True)
        try:
            process.start()
        except Exception:
            for conn in (parent, child):
                try:
                    conn.close()
                except OSError:
                    pass
            raise
        child.close()

        replaced_process: Any = None
        replaced_connection: Connection | None = None
        with self._lock:
            if self._generation != expected_generation:
                # Cancelled while Process.start() was in flight; never expose it.
                discard_process, discard_connection = process, parent
                process = None
            else:
                discard_process = None
                discard_connection = None
                if self._process is not None or self._connection is not None:
                    replaced_process, self._process = self._process, None
                    replaced_connection, self._connection = self._connection, None
                self._process = process
                self._connection = parent
                self._worker_generation = expected_generation
        if discard_process is not None:
            _kill_and_reap(discard_process, discard_connection)
            return None
        if replaced_process is not None or replaced_connection is not None:
            _kill_and_reap(replaced_process, replaced_connection)
        return process, parent

    @property
    def alive(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.is_alive()

    def _terminate_worker(self, expected_generation: int, expected_process: Any) -> None:
        process: Any = None
        connection: Connection | None = None
        with self._lock:
            if self._worker_generation == expected_generation and self._process is expected_process:
                process, self._process = self._process, None
                connection, self._connection = self._connection, None
        _kill_and_reap(process, connection)

    def cancel(self) -> None:
        """Stop provider work for a cancelled search without waiting for the deadline."""
        with self._lock:
            self._generation += 1
            process, self._process = self._process, None
            connection, self._connection = self._connection, None
        _kill_and_reap(process, connection)

    def close(self) -> None:
        with self._lock:
            self._generation += 1
            process, self._process = self._process, None
            connection, self._connection = self._connection, None
        if connection is not None and process is not None and process.is_alive():
            try:
                connection.send(None)
            except (OSError, ValueError):
                pass
        _kill_and_reap(process, connection)

    def run(self, request: LookupRequest) -> LookupRows:
        return self.run_call(request, generation=self.begin_call())

    def run_call(self, request: LookupRequest, *, generation: int) -> LookupRows:
        providers = tuple(request.providers)
        worker = self._ensure_worker(generation)
        if worker is None:
            return LookupRows(errors={provider: "worker_terminated" for provider in providers})
        process, connection = worker
        try:
            connection.send(_request_payload(request))
        except (OSError, ValueError):
            self._terminate_worker(generation, process)
            if self._is_cancelled(generation):
                return LookupRows(errors={provider: "worker_terminated" for provider in providers})
            return LookupRows(errors={provider: "worker_unavailable" for provider in providers})
        deadline = time.monotonic() + request.timeout_s
        message: object = None
        while True:
            if self._is_cancelled(generation):
                return LookupRows(errors={provider: "worker_terminated" for provider in providers})
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._terminate_worker(generation, process)
                return LookupRows(errors={provider: "timeout" for provider in providers}, timed_out=True)
            if not process.is_alive():
                self._terminate_worker(generation, process)
                return LookupRows(errors={provider: "worker_terminated" for provider in providers})
            try:
                if connection.poll(min(remaining, 0.1)):
                    message = connection.recv()
                    break
            except (EOFError, OSError, ValueError):
                self._terminate_worker(generation, process)
                return LookupRows(errors={provider: "worker_terminated" for provider in providers})
        if self._is_cancelled(generation):
            return LookupRows(errors={provider: "worker_terminated" for provider in providers})
        if not isinstance(message, dict) or "ok" not in message:
            self._terminate_worker(generation, process)
            error = str(message.get("error")) if isinstance(message, dict) else "bad_response"
            return LookupRows(errors={provider: error for provider in providers})
        payload = message["ok"]
        assert isinstance(payload, dict)
        rows = payload.get("rows")
        errors = payload.get("errors")
        warnings = payload.get("warnings")
        log_warnings = payload.get("log_warnings")
        return LookupRows(
            rows=tuple(row for row in rows if isinstance(row, Mapping)) if isinstance(rows, list) else (),
            errors={str(key): str(value) for key, value in errors.items()} if isinstance(errors, Mapping) else {},
            warnings={
                str(key): tuple(str(item) for item in items)
                for key, items in warnings.items()
                if isinstance(items, list | tuple)
            }
            if isinstance(warnings, Mapping)
            else {},
            log_warnings=tuple(
                (
                    str(item["provider"]) if item.get("provider") is not None else None,
                    str(item["message"]),
                )
                for item in log_warnings
                if isinstance(item, Mapping) and item.get("message")
            )
            if isinstance(log_warnings, list)
            else (),
        )


def _strip_hidden_blocks(raw: str) -> str:
    """Remove script/style blocks in O(n) time, failing closed on unclosed tags."""
    pieces: list[str] = []
    pos = 0
    while pos < len(raw):
        opening = _HIDDEN_OPEN.search(raw, pos)
        if opening is None:
            pieces.append(raw[pos:])
            break
        pieces.append(raw[pos : opening.start()])
        pieces.append(" ")
        tag = opening.group(1).casefold()
        closing = _HIDDEN_CLOSE[tag].search(raw, opening.end())
        if closing is None:
            break
        pos = closing.end()
    return "".join(pieces)


def _plain_text(raw: str) -> str:
    value = _strip_hidden_blocks(raw)
    if _HTML_TAG.search(value):
        value = " ".join(value.split())
    value = _LIST_TAG.sub("\n- ", value)
    value = _BREAK_TAG.sub("\n", value)
    value = _MARKDOWN_LINK.sub(lambda match: match.group(1), value)
    value = _HTML_TAG.sub(" ", value)
    value = html.unescape(value).replace("\r\n", "\n").replace("\r", "\n")
    value = _CONTROL.sub("", value)
    return "\n".join(" ".join(line.split()) for line in value.split("\n")).strip()


def _hard_pii(text: str) -> bool:
    return bool(redact_hard_pii(text)[1])


def _safe_label(raw: str) -> str:
    safe = extract_and_scrub_local_pii(_plain_text(raw)).llm_safe_text
    safe = " ".join(_CONTROL.sub("", safe).split())[:200]
    return safe or "[REDACTED]"


def sanitize_description(raw: object, *, max_bytes: int) -> tuple[str | None, DescriptionIssue | None]:
    """Return one complete sanitized description or a typed issue; never truncate."""
    if not isinstance(raw, str) or not raw.strip():
        return None, "missing"
    if len(raw.encode("utf-8")) > max(max_bytes * 4, _MIN_RAW_DESCRIPTION_BYTES):
        return None, "oversize"
    text = _plain_text(raw)
    if not text:
        return None, "missing"
    if has_identifier_value(raw) or has_identifier_value(text):  # a mention like "criminal record check" is fine
        return None, "needs_human"
    safe = extract_and_scrub_local_pii(text).llm_safe_text
    safe = _CONTROL.sub("", safe).strip()
    if not safe:
        return None, "missing"
    if len(safe.encode("utf-8")) > max_bytes:
        return None, "oversize"
    return safe, None


def _text(row: Mapping[str, object], key: str) -> str | None:
    value = row.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _provider_job_id(provider: Provider, raw_id: str) -> str | None:
    prefix = _JOBSPY_ID_PREFIXES[provider]
    if raw_id.startswith(prefix):
        stripped = raw_id[len(prefix) :].strip()
        return stripped or None
    return raw_id


def _number(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(float(value)) or value <= 0:
        return None
    return Decimal(str(value))


def _board_url(provider: str, job_id: str, raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    candidate = raw.strip()
    if not candidate or _URL_FORBIDDEN.search(candidate):
        return None
    try:
        parts = urlsplit(candidate)
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname
    if (
        parts.scheme != "https"
        or not host
        or not parts.netloc.isascii()
        or parts.netloc.lower() != host
        or len(host) > 253
        or _ASCII_DNS_HOST.fullmatch(host) is None
        or parts.username is not None
        or parts.password is not None
        or "@" in parts.netloc
        or port is not None
        or ":" in parts.netloc
        or _URL_FORBIDDEN.search(parts.path)
    ):
        return None
    domain = f"{provider}.com"
    if host != domain and not host.endswith("." + domain):
        return None
    if provider == "indeed":
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if key in {"jk", "vjk"} and value == job_id:
                path = parts.path if parts.path.startswith("/") else "/viewjob"
                return urlunsplit(("https", host, path, urlencode([(key, job_id)]), ""))
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if job_id not in segments:
        return None
    return urlunsplit(("https", host, "/" + "/".join(segments), "", ""))


def _apply_url(raw: str | None) -> str | None:
    """Employer apply URL from JobSpy's direct link; board hosts (LinkedIn) never qualify."""
    if raw is None or _URL_FORBIDDEN.search(raw):
        return None
    try:
        parts = urlsplit(raw)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme != "https" or not host or host == "linkedin.com" or host.endswith(".linkedin.com"):
        return None
    return raw


def _location(raw: str | None, requested_country: str) -> JobLocation | None:
    """Parse a provider location without guessing unsupported geography."""
    if not raw:
        return None
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if len(parts) == 1:
        code = _country_code(parts[0])
        return JobLocation(country_code=code) if code is not None else None
    country: str | None = None
    last = parts[-1]
    if len(last) == 2 and _is_subdivision("US", last) and requested_country.upper() != "US":
        # "San Francisco, CA" in a Canadian query must stay unknown rather
        # than treating a state code as the country Canada.
        return None
    if not _is_subdivision(requested_country, last):
        code = _country_code(last)
        if code is not None:
            country = code
            parts = parts[:-1]
    if country is None and len(parts) > 1 and _is_subdivision(requested_country, parts[-1]):
        # A trailing subdivision code ("San Francisco, CA") is evidence for the
        # country the query was scoped to, never a country of its own.
        country = requested_country.upper()
    if country is None:
        return None
    city = parts[0] if parts else None
    region = parts[1] if len(parts) > 1 else None
    if city is None and region is None:
        return None
    return JobLocation(country_code=country, region=region, city=city)


def _posted_on(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _compensation(row: Mapping[str, object]) -> JobCompensation | None:
    if _text(row, "salary_source") == "estimated":
        return None
    currency = _text(row, "currency")
    interval = _text(row, "interval")
    period = _INTERVALS.get((interval or "").casefold())
    if currency is None or period is None or re.fullmatch(r"[A-Za-z]{3}", currency) is None:
        return None
    minimum, maximum = _number(row.get("min_amount")), _number(row.get("max_amount"))
    if minimum is None and maximum is None:
        return None
    try:
        return JobCompensation(
            currency=currency.upper(), period=period, minimum=minimum, maximum=maximum
        )
    except ValidationError:
        return None


def _work_mode(row: Mapping[str, object]) -> WorkMode | None:
    value = row.get("is_remote")
    if value is True:
        return "remote"
    # JobSpy exposes only `is_remote`; False means non-remote (onsite or hybrid).
    if value is False:
        return "onsite"
    return None


def _project_row(
    row: Mapping[str, object], query: SearchQuery, *, max_bytes: int
) -> ProviderPosting | None:
    raw_provider = _text(row, "site")
    provider: Provider
    if raw_provider == "indeed":
        provider = "indeed"
    elif raw_provider == "linkedin":
        provider = "linkedin"
    else:
        return None
    raw_job_id = _text(row, "id")
    title, company = _text(row, "title"), _text(row, "company")
    if raw_job_id is None or title is None or company is None or provider not in query.providers:
        return None
    job_id = _provider_job_id(provider, raw_job_id)
    if job_id is None:
        return None
    if (
        len(title.encode("utf-8")) > _MAX_RAW_LABEL_BYTES
        or len(company.encode("utf-8")) > _MAX_RAW_LABEL_BYTES
    ):
        return None
    url = _board_url(provider, job_id, row.get("job_url") or row.get("job_url_direct"))
    if url is None:
        return None
    plain_title = _plain_text(title)
    plain_company = _plain_text(company)
    labels_unsafe = (
        _hard_pii(title)
        or _hard_pii(plain_title)
        or _hard_pii(company)
        or _hard_pii(plain_company)
    )
    description: str | None
    issue: DescriptionIssue | None
    if labels_unsafe:
        description, issue = None, "needs_human"
    else:
        description, issue = sanitize_description(row.get("description"), max_bytes=max_bytes)
    location = _location(_text(row, "location"), query.country_code)
    work_mode = _work_mode(row)
    remote_countries = (
        (location.country_code,) if work_mode == "remote" and location and location.country_code else ()
    )
    try:
        facts = JobPostingFacts(
            title=_safe_label(title),
            company=_safe_label(company),
            location=location,
            work_mode=work_mode,
            remote_country_codes=remote_countries,
            posted_on=_posted_on(row.get("date_posted")),
            compensation=_compensation(row),
        )
        return ProviderPosting(
            alias=JobAlias(
                source=JobSourceKey(provider=provider, provider_job_id=job_id),
                url=url,
            ),
            facts=facts,
            description=description,
            description_issue=issue,
            apply_url=_apply_url(_text(row, "job_url_direct")),
            requisition_id=_text(row, "requisition_id")
            or ((found := _REQUISITION.search(description or "")) and found[1]),
        )
    except ValidationError:
        return None


def _warning_status(warnings: tuple[str, ...]) -> CoverageStatus | None:
    for warning in warnings:
        lowered = warning.casefold()
        if any(token in lowered for token in _NEEDS_HUMAN):
            return "needs_human"
        # An ambiguous pagination stop must not be reported as exhaustion, and
        # it also contains the word "throttled", so it is checked first.
        if any(token in lowered for token in _AMBIGUOUS_STOP):
            return "coverage_unknown"
        if any(token in lowered for token in _RATE_LIMIT):
            return "rate_limited"
        if any(token in lowered for token in _TRUNCATED):
            return "coverage_unknown"
    return None


def _error_status(message: str) -> CoverageStatus:
    lowered = message.casefold()
    if any(token in lowered for token in _RATE_LIMIT):
        return "rate_limited"
    if any(token in lowered for token in _NEEDS_HUMAN):
        return "needs_human"
    if "timeout" in lowered or "timed out" in lowered:
        return "timeout"
    if "unavailable" in lowered or "not found" in lowered or "worker" in lowered:
        return "unavailable"
    return "bad_response"


class JobSpyAdapter:
    """JobSpy discovery behind ``JobSearchPort`` with typed per-board coverage."""

    def __init__(
        self,
        *,
        timeout_s: float = 120.0,
        max_description_bytes: int = 131_072,
        runner: LookupRunner | None = None,
    ) -> None:
        if timeout_s <= 0 or max_description_bytes < 1:
            raise ValueError("jobs:invalid_adapter_bounds")
        self._timeout_s = timeout_s
        self._max_bytes = max_description_bytes
        self._runner: LookupRunner = runner if runner is not None else ChildProcessLookupRunner()
        self.last_error = ""  # the last provider failure of this adapter, for the run report

    def close(self) -> None:
        self._runner.close()

    async def search(self, query: SearchQuery) -> BoardSearchResult:
        request = LookupRequest(
            title=query.title,
            country_code=query.country_code,
            region=query.region,
            city=query.city,
            work_mode=query.work_mode,
            providers=tuple(query.providers),
            timeout_s=self._timeout_s,
            offset=query.offset,
        )
        if isinstance(self._runner, ChildProcessLookupRunner):
            generation = self._runner.begin_call()
            runner = self._runner
            task = asyncio.create_task(asyncio.to_thread(runner.run_call, request, generation=generation))
        else:
            task = asyncio.create_task(asyncio.to_thread(self._runner.run, request))
        try:
            outcome = await task
        except asyncio.CancelledError:
            if isinstance(self._runner, ChildProcessLookupRunner):
                self._runner.cancel()
            raise
        except Exception as exc:
            self.last_error = error_text(exc)
            for provider in query.providers:
                print(f"jobspy:{provider}:{self.last_error}", file=sys.stderr)
            return BoardSearchResult(
                postings=(),
                coverage=tuple(
                    LookupCoverage(query_ordinal=query.query_ordinal, provider=provider, status="unavailable")
                    for provider in query.providers
                ),
            )
        coverage: list[LookupCoverage] = []
        errors = outcome.errors or {}
        warnings = outcome.warnings or {}
        if outcome.timed_out:
            return BoardSearchResult(
                postings=(),
                coverage=tuple(
                    LookupCoverage(query_ordinal=query.query_ordinal, provider=provider, status="timeout")
                    for provider in query.providers
                ),
            )
        for provider in query.providers:
            message = errors.get(provider)
            provider_warnings = (
                *warnings.get(provider, ()),
                *(
                    text
                    for logged_provider, text in outcome.log_warnings
                    if logged_provider is None or logged_provider == provider
                ),
            )
            status: CoverageStatus
            if message:
                status = _error_status(message)
            elif throttled := _warning_status(provider_warnings):
                status = throttled
            else:
                status = "exhausted_supported_search"
            coverage.append(
                LookupCoverage(
                    query_ordinal=query.query_ordinal,
                    provider=provider,
                    status=status,
                )
            )
        postings = tuple(
            posting
            for row in outcome.rows
            if (posting := _project_row(row, query, max_bytes=self._max_bytes)) is not None
        )
        return BoardSearchResult(postings=postings, coverage=tuple(coverage))


__all__ = [
    "ChildProcessLookupRunner",
    "JobSpyAdapter",
    "LookupRequest",
    "LookupRows",
    "LookupRunner",
    "sanitize_description",
]
