"""Stage 11 benchmark (``python -m job_automation bench 11-pipeline``): the bounded run loop, offline.

Real pre-check, JD locator, chunker, extractor (recorded model output), match and loop; fake board, page,
history and writer. No real browser, Ollama or network.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import statistics
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from job_automation.benchmarks.forms import gh_full_form, make_pair
from job_automation.benchmarks.runner import meets
from job_automation.forms.application.service import FillStep, FormCursor, SubmitStep
from job_automation.infrastructure.browser.jd_page import locate_jd
from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd, escaped
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, SQLiteJobModelCache
from job_automation.jobs.application.pipeline import (
    FormOutcome,
    PipelinePorts,
    PrescreenProfile,
    RunReport,
    TailoredPosting,
    posting_key,
    resolve_jd,
    resume_pipeline,
    run_pipeline,
)
from job_automation.jobs.domain.models import (
    Job,
    JobAlias,
    JobModel,
    JobPostingFacts,
    JobSourceKey,
    ProviderPosting,
    SkillReq,
)
from job_automation.jobs.domain.policies import (
    RANK_SCHEME,
    CandidateBackground,
    Qualification,
    RankScheme,
    degree_level,
)
from job_automation.jobs.ports import JobChunks, JobModelCache, PageRead, SearchQuery
from job_automation.orchestration.run_edges import OutcomeRecord, ParkedItem, ParkedRecord, SeenRecord, VersionStamp
from job_automation.orchestration.run_graph import open_sqlite_checkpointer
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot
from job_automation.skills.domain.models import normalize_skill_name
from job_automation.skills.domain.resolver import owned_keys, skill_closure
from job_automation.skills.domain.seed import build_seed_catalog

CASES_ROOT = Path(__file__).resolve().parents[3] / "benchmarks" / "11-pipeline"
SPLITS = ("tuning", "held-out")
BASELINE = CASES_ROOT / "baseline.json"  # ``{"p50_ms": ...}``: a reference only, wall time differs per machine
_CATALOG = ("Python", "Django", "SQL", "Go", "AWS", "Kubernetes", "Rust", "MS SQL", "unit tests")
_QUERY = SearchQuery(query_ordinal=0, title="Developer", country_code="CA", work_mode="remote", providers=("indeed",))
_URL = "https://jobs.example.test/"
GREENHOUSE_PAGE = gh_full_form()  # S35-04: the offline Greenhouse page fixture shared with the 04-forms and 07-run rigs


class _Recorded:
    """Replays the recorded model output for the posting whose chunks are in the request."""

    def __init__(self, outputs: dict[str, object]) -> None:
        self.outputs = outputs

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        text = request.messages[-1].content
        payload = next(out for marker, out in self.outputs.items() if marker in text)
        try:
            parsed = schema.model_validate(payload)
        except ValueError as exc:
            raise LLMSchemaError("recorded:schema") from exc
        usage = UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1)
        return LLMResult(request_id=request.request_id, parsed=parsed, model_name="recorded", usage=usage)


def _posting(item: dict[str, Any]) -> ProviderPosting:
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id=item["id"]),
            url="https://www.indeed.com/viewjob?jk=" + item["id"],
        ),
        facts=JobPostingFacts(title="Developer", company="Example " + item["id"], remote_country_codes=()),
        description=item["description"],
        description_issue=None if item["description"] else "missing",
        apply_url=item.get("apply_url", _URL + item["id"]),  # S35: a case may carry an employer (Greenhouse) URL
    )


def _key(posting: ProviderPosting) -> str:
    """The outcome key the pipeline writes for a posting (same digest as ``run_pipeline``)."""
    return hashlib.sha256(posting_key(posting).encode()).hexdigest()[:12]


def _background(candidate: dict[str, Any]) -> CandidateBackground:
    """Total years (default: the largest skill year, D14) and education of the case candidate."""
    years = candidate.get("years", max(candidate["skills"].values(), default=0))
    education = []
    for item in candidate.get("education", []):
        level = degree_level(item["credential"])
        if level is not None:
            education.append((level, bool(item["expected"])))
    return CandidateBackground(round(Decimal(str(years)) * 12), tuple(education))


async def _drive(
    case: dict[str, Any],
    cache: JobModelCache | None = None,
    scheme: RankScheme = RANK_SCHEME,
    log: list[tuple[str, Any]] | None = None,
) -> tuple[RunReport, dict[tuple[str, str], Any]]:
    def note(name: str) -> None:  # the form and record calls, only when a test asks for them (S10)
        if log is not None:
            log.append((name, None))

    async def form(job: Job, key: str) -> FormOutcome:
        note("form")
        return FormOutcome("applied")

    postings = [_posting(item) for item in case["postings"]]
    by_url = {item.get("apply_url", _URL + item["id"]): item for item in case["postings"]}
    files: dict[tuple[str, str], Any] = {}
    seen = {posting_key(p) for p in postings if p.alias.source.provider_job_id in case["seen"]}

    class _Page:
        async def read(self, url: str) -> PageRead:
            page = by_url[url]["page"]
            return PageRead.model_validate(
                {**page, "final_url": page["final_url"] or url, "blocks": tuple(page["blocks"])}
            )

    recorded = {
        escaped(chunk_jd(str(await resolve_jd(p, _Page(), locate_jd)), _CATALOG).model_dump_json()): item["recorded"]
        for p, item in zip(postings, case["postings"], strict=True)
        if item["recorded"] is not None
    }
    skills, authorized = case["candidate"]["skills"], case["candidate"]["authorized"]

    async def search(query: SearchQuery) -> list[ProviderPosting]:
        return postings[query.offset : query.offset + 10]

    catalog = build_seed_catalog()

    def supported(item: Qualification) -> bool:
        target = normalize_skill_name(item.name)
        held = [Decimal(years) for name, years in skills.items() if target in skill_closure(catalog, name)]
        return bool(held) and (item.minimum_years is None or max(held) >= item.minimum_years)

    class _Auth:
        def __init__(self, code: str) -> None:
            self.country_code, self.authorized, self.requires_sponsorship = code, True, False

    async def tailor(job: Job) -> dict[str, str] | TailoredPosting:
        files = {"resume.txt": f"Synthetic résumé for {job.posting.company}", "letter.txt": "Synthetic letter"}
        if case.get("tailor_gate") == "parked":  # S10: the gate parks a hard-flagged posting (A10-R30)
            return TailoredPosting(
                files=files, resume_flags=(), letter_flags=(), gate="parked", hard=("gap_admission",), gate_calls=1
            )
        return files

    async def no_sleep(_: float) -> None:
        return None

    ports = PipelinePorts(
        rank_scheme=scheme,
        background=lambda: _background(case["candidate"]),
        run_id=case["id"],
        query=_QUERY,
        search=search,
        seen=lambda keys: {key: "skipped" for key in keys if key in seen},
        record=lambda *args: note("record"),
        applied=lambda posting: posting.alias.source.provider_job_id in case["applied"],
        jd_page=_Page(),
        locate_jd=locate_jd,
        chunk=lambda text: chunk_jd(text, _CATALOG),
        extractor=LLMJobModelExtractor(_Recorded(recorded)),
        evidence=lambda: (supported, tuple(_Auth(code) for code in authorized)),
        tailor=tailor,
        form=form if log is not None or "no_submit" in case else None,  # S35-04: Greenhouse route reaches form
        write=lambda key, name, data: files.__setitem__((key, name), data),
        sleep=no_sleep,
        profile=(lambda: PrescreenProfile(owned_keys(catalog, skills), False, False))
        if case.get("prescreen")
        else None,
        cache=cache,
        prompt_version="bench",
        outcomes=_ResumeStore({key: SeenRecord("skipped", case["seen_reason"], None, 0, ()) for key in seen})
        if "seen_reason" in case
        else None,  # FIX-R2-05: the stored reason a duplicate row keeps
        form_sites=frozenset(case["form_sites"]) if "form_sites" in case else None,  # S35 D3: absent = no filter
        no_submit=bool(case.get("no_submit", False)),  # S35 D13
    )
    return await run_pipeline(ports, max_requests=3, backoff=0.0), files


def _score(case: dict[str, Any], report: RunReport, files: dict[tuple[str, str], Any], ms: float) -> dict[str, Any]:
    got = [o.reason or ("parked" if o.gate == "parked" else "tailored") for o in report.postings]
    jd, chunks, fields = [0, 0], [0, 0], [0, 0]
    by_key = {_key(_posting(item)): item for item in case["postings"]}  # one report row per key (FIX-R2-05)
    for item, outcome in ((by_key[o.key], o) for o in report.postings if o.key in by_key):
        if item["page"] is not None or item["description"]:
            expected = next(e for e, o in zip(case["outcomes"], report.postings, strict=False) if o is outcome)
            if expected not in ("duplicate", "applied"):
                jd[1] += 1
                jd[0] += ((outcome.key, "jd.json") in files) == (not expected.startswith("jd_"))
        stored = files.get((outcome.key, "chunks.json"), {})
        for key, want in item["chunks"].items():
            if stored:
                chunks[1] += 1
                chunks[0] += stored[key] == "" if want == "" else want in stored[key]
        model = files.get((outcome.key, "job.json"), {})
        for key, want in item["fields"].items():
            if model:
                fields[1] += 1
                fields[0] += model.get(key) == want
    position = {_key(_posting(item)): i for i, item in enumerate(case["postings"])}
    tailored = [position.get(o.key) for o in report.postings if o.last_step in ("tailored", "form")]
    rank = tailored == [case["tailored_index"]] if "tailored_index" in case else None  # the best-ranked one
    matched = True
    for outcome in report.postings:  # the report is ordered by outcome, not by posting: pair by key
        item = case["postings"][position[outcome.key]] if outcome.key in position else {}
        for path, want in item.get("match", {}).items():
            got_value: Any = files.get((outcome.key, "match.json"), {})
            for part in path.split("."):
                got_value = got_value.get(part) if isinstance(got_value, dict) else None
            matched = matched and got_value == want
    kept = [o.original_reason for o in report.postings if o.reason == "duplicate"]  # FIX-R2-05: reason is kept
    reasons_ok = kept == case.get("original_reasons", kept)
    row = {
        "route": got == case["outcomes"] and report.model_calls == case.get("calls", report.model_calls)
        and rank is not False and matched and reasons_ok,
        "rank": rank, "case_id": case["id"], "jd": jd, "chunks": chunks, "fields": fields, "ms": ms,
        "calls": report.model_calls, "postings": len(report.postings), "requests": report.jobspy_requests,
        "deterministic": sum(1 for o in report.postings if o.last_step in ("precheck", "jd")),
    }  # fmt: skip
    if "form_sites" in case or "no_submit" in case:  # S35-04: only the Greenhouse-route cases carry these metrics
        row["reach_form"] = sum(1 for o in report.postings if o.last_step == "form")
        row["missing_answers"] = sum(1 for r in report.form_reasons if r.startswith("MISSING"))
    return row


def run_benchmark(split: str, cases_dir: Path | None = None, scheme: RankScheme = RANK_SCHEME) -> list[dict[str, Any]]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    rows = []
    for case in data["cases"]:
        started = time.perf_counter()
        if case.get("cache"):  # a re-run over the same SQLite cache; only the second run is scored
            with tempfile.TemporaryDirectory() as tmp:
                database = SQLiteDatabase(Path(tmp).resolve() / "bench.db")
                database.apply_migrations()
                cache = SQLiteJobModelCache(database)
                asyncio.run(_drive(case, cache, scheme))
                started = time.perf_counter()
                report, files = asyncio.run(_drive(case, cache, scheme))
        else:
            report, files = asyncio.run(_drive(case, None, scheme))
        rows.append(_score(case, report, files, (time.perf_counter() - started) * 1000))
    return rows + run_resume_benchmark(split, cases_dir)


RESUME_FILE = "resume-v1.json"  # S19: optional beside each split's cases-v1.json; absent = no resume rows
_FULL = "Requirements\n- 3+ years of Python\n" + "Synthetic platform work for example customers. " * 15
_STAMPS = {
    "A": VersionStamp("extractor-1", "matcher-1", "catalog-1", "profile-1"),
    "B": VersionStamp("extractor-1", "matcher-2", "catalog-1", "profile-1"),  # a matcher rule change (D18)
}
_RESUME_QUERY = SearchQuery(
    query_ordinal=0, title="Developer", country_code="CA", work_mode="remote", providers=("indeed",)
)


@dataclass(frozen=True)
class _Right:
    country_code: str
    authorized: bool = True
    requires_sponsorship: bool = False


class _ResumePage:
    async def read(self, url: str) -> PageRead:
        return PageRead(status=404, final_url=url)  # never read: every resume posting carries its description


class _ResumeResolver:
    def pending(self, parked: Sequence[ParkedRecord]) -> list[ParkedItem]:
        return [
            ParkedItem(
                job_key=p.job_key, employer=p.employer, reasons=[p.reason] if p.reason else [], resumable=p.resumable
            )
            for p in parked
        ]

    def questions(self, selected: Sequence[Any]) -> list[Any]:
        return []

    def close(self, key: str) -> None:
        return None


class _ResumeLedger:
    """One submit attempt per posting across the case's runs (D22): a second reservation never clicks."""

    def __init__(self) -> None:
        self.keys: set[str] = set()

    def reserve(self, idem_key: str, run_id: str, key: str) -> bool:
        if key in self.keys:
            return False
        self.keys.add(key)
        return True


class _ResumeStore:
    """An in-memory outcome store with the production read rule: the latest row wins, `applied` is sticky."""

    def __init__(self, seeds: dict[str, SeenRecord]) -> None:
        self.seen = dict(seeds)

    def latest(self) -> dict[str, SeenRecord]:
        return dict(self.seen)

    def record(self, run_id: str, key: str, row: OutcomeRecord) -> None:
        old = self.seen.get(key)
        if old is not None and old.outcome == "applied":
            return
        retries = (old.retries if old else 0) + (1 if row.outcome == "failed" else 0)
        self.seen[key] = SeenRecord(row.outcome, row.reason, row.stamp, retries, row.documents)

    def parked(self) -> list[ParkedRecord]:
        return [
            ParkedRecord(key, rec.reason, bool(rec.docs), rec.docs)
            for key, rec in self.seen.items()
            if rec.outcome == "parked"
        ]


class _ResumeSession:
    """The driver-held pages of one process: a restart holds no page, so the form reopens and refills (D8)."""

    def __init__(self) -> None:
        self.pages: dict[str, Any] = {}
        self.kept: dict[str, Any] = {}

    def page(self, job_key: str) -> Any:
        return self.pages.get(job_key)

    def open_page(self, job_key: str, url: str) -> Any:
        return self.pages.setdefault(job_key, object())

    def scratch(self, job_key: str) -> Any:
        return self.kept.get(job_key)

    def keep(self, job_key: str, scratch: Any) -> None:
        self.kept[job_key] = scratch

    def close(self) -> None:
        self.pages.clear()


class _ResumeHandler:
    """Answers each interrupt from the case script; Ctrl-C (KeyboardInterrupt) at `pause_at`, EOF past the script."""

    def __init__(self, answers: dict[str, list[Any]], pause_at: str | None) -> None:
        self.answers = {kind: list(values) for kind, values in answers.items()}
        self.pause_at = pause_at
        self.kinds: list[str] = []

    def __call__(self, payload: Any) -> Any:
        kind = str(payload["kind"])
        self.kinds.append(kind)
        if kind == self.pause_at:
            raise KeyboardInterrupt
        values = self.answers.get(kind)
        if not values:
            return "eof"
        value = values.pop(0)
        if kind == "resolve_select" and isinstance(value, dict):  # "@all": finish every parked posting
            parked = [item["job_key"] for item in payload["parked"]]
            finish = parked if value.get("finish") == ["@all"] else value.get("finish", [])
            return {"finish": finish, "close": value.get("close", [])}
        return value


class _ResumeSteps:
    """The step API: a scripted fill status per call, one click per submit, OSError at the fill when `error`."""

    def __init__(self, script: list[str], *, error: bool) -> None:
        self.script, self.error = list(script), error
        self.clicks = 0
        self.fills = 0

    async def fill(
        self,
        page: Any,
        job: Job,
        pair: Any,
        cursor: FormCursor | None,
        *,
        resume_path: str,
        letter_path: str | None = None,
        recheck: bool = False,
        resume_context: str | None = None,
    ) -> FillStep:
        if self.error:
            raise OSError("form socket closed")
        self.fills += 1
        status = self.script.pop(0) if self.script else "blocked"
        base = cursor or FormCursor(job.job_id, 0, (), "open", None)
        phase = {"captcha": "captcha", "review": "review", "auto_submit": "submitting"}.get(status, "filling")
        reasons = ("MISSING:Social security number",) if status == "parked" else ()
        return FillStep(status, replace(base, phase=phase), reasons, 1)  # type: ignore[arg-type]

    async def submit(self, page: Any, cursor: FormCursor) -> SubmitStep:
        self.clicks += 1
        return SubmitStep("applied")


async def _no_wait(_: float) -> None:
    return None


class _ResumeCase:
    """One case's world: the outcome store, the submit ledger and the files outlive a run; counters reset per run."""

    def __init__(self, case: dict[str, Any]) -> None:
        self.case = case
        self.postings = [_posting({"id": name, "description": _FULL}) for name in case["postings"]]
        seeds = {}
        for name, seed in case.get("seeds", {}).items():
            stamp = _STAMPS[seed["stamp"]] if seed.get("stamp") else None
            seeds[posting_key(self.by_name(name))] = SeenRecord(seed["outcome"], seed.get("reason"), stamp, 0, ())
        self.store = _ResumeStore(seeds)
        self.ledger = _ResumeLedger()
        self.files: dict[tuple[str, str], Any] = {}
        self.pairs: dict[str, Any] = {}  # job id -> the pair whose texts are the files written (sha256 matches, F3)
        self.session: _ResumeSession | None = None
        self.begin_run()

    def begin_run(self) -> None:
        self.extracted = self.tailored = self.queries = 0

    def by_name(self, name: str) -> ProviderPosting:
        return next(p for p in self.postings if p.alias.source.provider_job_id == name)

    def outcome_of(self, name: str) -> str | None:
        record = self.store.seen.get(posting_key(self.by_name(name)))
        return record.outcome if record else None

    async def search(self, query: SearchQuery) -> list[ProviderPosting]:
        self.queries += 1
        return self.postings[query.offset : query.offset + 10]

    async def extract(self, chunks: JobChunks) -> JobModel:
        self.extracted += 1
        return JobModel(countries=("CA",), required_skills=(SkillReq(name="Python"),))

    async def tailor(self, job: Job) -> TailoredPosting:
        self.tailored += 1
        name = job.posting.company.removeprefix("Example ")
        files: dict[str, str | bytes] = {"resume.txt": f"Synthetic résumé for {name}", "letter.txt": "Synthetic letter"}
        base = make_pair(job.job_id)
        pair = base.model_copy(
            update={
                "resume": base.resume.model_copy(update={"text": files["resume.txt"]}),
                "letter": base.letter.model_copy(update={"text": files["letter.txt"]}),
            }
        )
        self.pairs[job.job_id] = pair
        if name in self.case.get("parks", []):  # a hard-flagged posting the document gate parks (A10-R30)
            return TailoredPosting(
                files=files, resume_flags=(), letter_flags=(), gate="parked", hard=("gap_admission",), gate_calls=1,
                pair=pair,
            )  # fmt: skip
        return TailoredPosting(
            files=files, resume_flags=(), letter_flags=(), gate="passed", hard=(), gate_calls=0, pair=pair,
        )  # fmt: skip

    def read(self, key: str, name: str) -> bytes | None:
        data = self.files.get((key, name))
        if data is None or isinstance(data, bytes):
            return data
        return (data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)).encode("utf-8")

    def ports(
        self, run: dict[str, Any], handler: _ResumeHandler, steps: _ResumeSteps, session: _ResumeSession,
        saver: Any, run_id: str,
    ) -> PipelinePorts:  # fmt: skip
        return PipelinePorts(
            run_id=run_id,
            query=_RESUME_QUERY,
            search=self.search,
            seen=lambda keys: {},
            record=lambda *args: None,
            applied=lambda posting: False,
            jd_page=_ResumePage(),
            locate_jd=lambda read: "jd_not_found",
            chunk=lambda text: JobChunks(requirements=text),
            extractor=self,
            evidence=lambda: ((lambda q: True), (_Right("CA"),)),
            tailor=self.tailor,
            write=lambda key, name, data: self.files.__setitem__((key, name), data),
            sleep=_no_wait,
            cache=None,
            prompt_version="bench",
            session=session,
            run_max_postings=int(self.case.get("run_max_postings", 1)),
            checkpointer=saver,
            interrupts=handler,
            resolver=_ResumeResolver(),
            submit_ledger=self.ledger,
            form_steps=steps,
            outcomes=self.store,
            versions=lambda: _STAMPS[run.get("versions", "A")],
            read=self.read,
            stored_pair=lambda job_id: self.pairs.get(job_id) or make_pair(job_id),
        )


def _resume_run(world: _ResumeCase, index: int, run: dict[str, Any], root: Path) -> dict[str, Any]:
    """One process: a fresh graph, session and handler on the same run-state.db; `resume` continues the open thread."""
    world.begin_run()
    saver = open_sqlite_checkpointer(root / "run-state.db")
    handler = _ResumeHandler(run.get("answers", {}), run.get("pause_at"))
    steps = _ResumeSteps(run.get("steps", []), error=bool(run.get("error")))
    # a restart holds no page (D8); `same_process` keeps the live page of the run before (S31-03)
    session = world.session if run.get("same_process") and world.session is not None else _ResumeSession()
    world.session = session
    ports = world.ports(run, handler, steps, session, saver, f"{world.case['id']}-{index}")
    try:
        if run.get("resume"):
            report = asyncio.run(resume_pipeline(ports, run_id=None))
        else:
            report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    finally:
        saver.conn.close()
    return {
        "stopped": report.stopped, "kinds": handler.kinds, "extracted": world.extracted, "tailored": world.tailored,
        "queries": world.queries, "clicks": steps.clicks, "fills": steps.fills,
        "reasons": [o.original_reason or o.reason for o in report.postings], "calls": report.model_calls,
        "postings": len(report.postings), "requests": report.jobspy_requests,
    }  # fmt: skip


def _score_resume(
    case: dict[str, Any], world: _ResumeCase, observed: list[dict[str, Any]], ms: float
) -> dict[str, Any]:
    expect = case["expect"]
    runs_ok = len(observed) == len(expect["runs"]) and all(
        all(got.get(key) == want for key, want in exp.items())
        for got, exp in zip(observed, expect["runs"], strict=True)
    )
    outcomes_ok = {name: world.outcome_of(name) for name in expect["outcomes"]} == expect["outcomes"]
    resumed = [index for index, run in enumerate(case["runs"]) if run.get("resume")]
    # every process of the case is paid for: the per-process counters (not the checkpoint's carried total) are summed
    calls = sum(o["extracted"] + o["tailored"] for o in observed)
    return {
        "case_id": case["id"], "scenario": case["scenario"], "route": outcomes_ok, "rank": None,
        "jd": [0, 0], "chunks": [0, 0], "fields": [0, 0], "ms": ms, "deterministic": 0,
        "calls": calls, "postings": sum(o["postings"] for o in observed),
        "requests": max((o["requests"] for o in observed), default=0),
        "processes": [{k: o[k] for k in ("extracted", "tailored", "queries")} for o in observed],  # per-process calls
        "resume_ok": runs_ok and outcomes_ok,  # the resumed runs repeat nothing and end where the script says
        "repeated": sum(observed[i]["extracted"] + observed[i]["tailored"] + observed[i]["queries"] for i in resumed),
    }  # fmt: skip


def run_resume_benchmark(split: str, cases_dir: Path | None = None) -> list[dict[str, Any]]:
    """The resume cases of a split (S19): each case is one or more fresh processes on one tmp run-state.db."""
    path = (cases_dir or CASES_ROOT) / split / RESUME_FILE
    if not path.exists():
        return []
    rows = []
    for case in json.loads(path.read_text(encoding="utf-8"))["cases"]:
        world = _ResumeCase(case)
        started = time.perf_counter()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            observed = [_resume_run(world, index, run, root) for index, run in enumerate(case["runs"])]
        rows.append(_score_resume(case, world, observed, (time.perf_counter() - started) * 1000))
    return rows


def _share(pairs: Sequence[list[int]]) -> float:
    total = sum(p[1] for p in pairs)
    return round(sum(p[0] for p in pairs) / total, 4) if total else 1.0


def _baseline_p50() -> float:
    """The recorded p50, or 0.0 when there is no usable baseline (never a failure)."""
    try:
        return round(float(json.loads(BASELINE.read_text(encoding="utf-8"))["p50_ms"]), 2)
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def _metrics(rows: Sequence[dict[str, Any]]) -> dict[str, float]:
    postings = sum(r["postings"] for r in rows) or 1
    ranked = [r["rank"] for r in rows if r["rank"] is not None]
    resumed = [r for r in rows if "resume_ok" in r]
    return {
        "resume_accuracy": round(sum(r["resume_ok"] for r in resumed) / len(resumed), 4) if resumed else 0.0,
        "repeated_calls_after_resume": float(sum(r["repeated"] for r in resumed)),
        "route_accuracy": round(sum(r["route"] for r in rows) / len(rows), 4) if rows else 0.0,
        "rank_accuracy": round(statistics.mean(ranked), 4) if ranked else 0.0,
        "jd_found": _share([r["jd"] for r in rows]),
        "chunk_accuracy": _share([r["chunks"] for r in rows]),
        "extraction_accuracy": _share([r["fields"] for r in rows]),
        "calls_per_posting": round(sum(r["calls"] for r in rows) / postings, 4),
        "max_calls_per_posting": max((r["calls"] / max(r["postings"], 1) for r in rows), default=0.0),
        "jobspy_requests_per_run": max((r["requests"] for r in rows), default=0),
        "deterministic_share": round(sum(r["deterministic"] for r in rows) / postings, 4),
        "p50_ms": round(statistics.median([r["ms"] for r in rows]), 2) if rows else 0.0,
        "baseline_p50_ms": _baseline_p50(),
    }


def summarize_resume(rows: Sequence[dict[str, Any]]) -> dict[str, float]:
    """The metrics of the resume rows alone (S19): resume accuracy, repeated calls after a resume, route, calls."""
    return _metrics([r for r in rows if "resume_ok" in r])


def summarize(rows: Sequence[dict[str, Any]]) -> dict[str, float]:
    """The 11-pipeline metrics: resume rows feed only the resume metrics (F6), never cost, p50 or route."""
    main = _metrics([r for r in rows if "resume_ok" not in r])
    resume = summarize_resume(rows)
    main["resume_accuracy"] = resume["resume_accuracy"]
    main["repeated_calls_after_resume"] = resume["repeated_calls_after_resume"]
    routed = [r for r in rows if "reach_form" in r]
    if routed:  # S35-04: reported only when a case routes to a form
        main["reach_form"] = float(sum(r["reach_form"] for r in routed))
        main["missing_answers"] = float(sum(r["missing_answers"] for r in routed))
    return main


def passes(h: dict[str, float]) -> bool:
    return (
        meets("11-pipeline", h) and h["max_calls_per_posting"] <= 2 and h["jobspy_requests_per_run"] == 1
    )  # fmt: skip


_ROWS = tuple((k.replace("_", " "), k) for k in (
    "route_accuracy", "rank_accuracy", "jd_found", "chunk_accuracy", "extraction_accuracy", "calls_per_posting",
    "jobspy_requests_per_run", "deterministic_share", "p50_ms", "baseline_p50_ms",
))  # fmt: skip
