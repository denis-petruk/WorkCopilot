"""Stage 04 benchmark: synthetic HTML pages through the real fill, routing and CAPTCHA paths with recorded answers.

Run: ``python -m job_automation.form_benchmark [--cases DIR] [--save-dir DIR]``. Offline; no browser, mail or model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from job_automation.candidate.models import Candidate
from job_automation.extraction_benchmark import CountingLLMPort
from job_automation.extraction_benchmark_evidence import _atomic_write_private_json, capture_checkout_provenance
from job_automation.forms.page import FieldKind, FormField, PageSnapshot, detect_challenge
from job_automation.forms.service import ApplyResult, FormService
from job_automation.forms.submit import SubmissionGate
from job_automation.infrastructure.llm.form_answers import FORM_VERSION, LLMFormAnswerer
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.match_benchmark import _mean
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot
from job_automation.tailor_benchmark import build_candidate, build_job
from job_automation.tailoring.documents import Document, DocumentPair

CASES_ROOT = Path(__file__).resolve().parents[2] / "benchmarks" / "04-forms"
SPLITS = ("tuning", "held-out")


class _Dom(HTMLParser):
    """Reads fields, labels, frames and markers from a synthetic page."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.fields: dict[str, dict[str, Any]] = {}
        self.labels: dict[str, str] = {}
        self.frames: list[str] = []
        self.markers: list[str] = []
        self.final = self.auth = False
        self._label = self._select = ""
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        self.markers += [a["id"]] if "id" in a else []
        self.markers += a.get("class", "").split()
        self.final |= tag == "form" and "data-final" in a
        self.auth |= tag == "form" and "data-auth" in a
        if tag == "iframe":
            self.frames.append(a.get("src", ""))
        elif tag == "label":
            self._label = a.get("for", "")
        elif tag in ("input", "select", "textarea") and a.get("id"):
            kind = {"checkbox": "checkbox", "file": "file"}.get(a.get("type", ""), tag if tag != "input" else "text")
            self.fields[a["id"]] = {"kind": kind, "required": "required" in a, "options": [],
                                    "value": a.get("value", ""),
                                    "error": a.get("aria-invalid") == "true"}  # fmt: skip
            self._select = a["id"] if tag == "select" else ""
        elif tag == "option" and self._select:
            self.fields[self._select]["options"].append(a.get("value", ""))

    def handle_data(self, data: str) -> None:
        if self._label and data.strip():
            self.labels[self._label] = data.strip()
            self._label = ""
        elif self._select and data.strip():
            options = self.fields[self._select]["options"]
            if options and not options[-1]:
                options[-1] = data.strip()
            elif not options:
                options.append(data.strip())


@dataclass
class HtmlPage:
    """Fake live page over one or more synthetic HTML pages. ``advance`` and a successful auth move to the next."""

    pages: Sequence[str]
    autofill: dict[str, str] = field(default_factory=dict)
    progress: Sequence[Literal["success", "unclear"]] = ()
    auth_results: dict[str, Sequence[str]] = field(default_factory=dict)
    confirms: bool = True
    on_submit: Callable[[], None] = lambda: None
    index: int = 0
    values: dict[str, str] = field(default_factory=dict)
    advanced: int = 0
    clicks: int = 0
    filled: list[str] = field(default_factory=list)
    auth_calls: list[tuple[str, str, str, str]] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)

    def _dom(self) -> _Dom:
        return _Dom(self.pages[min(self.index, len(self.pages) - 1)])

    def _next(self) -> None:
        self.index, self.values = self.index + 1, {}

    async def snapshot(self) -> PageSnapshot:
        dom = self._dom()
        fields = tuple(
            FormField(
                id=i, label=dom.labels.get(i, i), kind=_kind(f["kind"]), required=f["required"],
                options=tuple(f["options"]), value=self.values.get(i, f["value"]), error=f["error"],
            )
            for i, f in dom.fields.items()
        )  # fmt: skip
        return PageSnapshot(
            fields=fields, frames=tuple(dom.frames), markers=tuple(dom.markers), final=dom.final, auth=dom.auth
        )

    async def fill(self, field_id: str, value: str) -> None:
        self.values[field_id] = value
        self.filled.append(field_id)

    async def upload(self, field_id: str, path: str) -> None:
        self.values[field_id] = Path(path).name
        self.values.update(self.autofill)

    async def advance(self) -> None:
        self.advanced += 1
        self._next()

    async def submit(self) -> None:
        self.clicks += 1
        self.on_submit()

    async def submitted(self) -> bool:
        return self.confirms

    async def captcha_status(self) -> Literal["success", "unclear"]:
        status = self.progress[0] if self.progress else "unclear"
        self.progress = self.progress[1:]
        if status == "success":
            self._next()
        return status

    async def auth(self, step: Any, email: str, secret: str = "", code: str = "") -> Any:
        self.auth_calls.append((step, email, secret, code))
        queue = list(self.auth_results.get(step, ()))
        result = queue.pop(0) if queue else "ok"
        self.auth_results[step] = queue
        if result == "ok" and step in ("login", "register"):
            self._next()
        return result

    async def enter_code(self, code: str) -> bool:
        self.codes.append(code)
        self._next()
        return True


def _kind(raw: str) -> FieldKind:
    return raw if raw in ("text", "textarea", "select", "checkbox", "file") else "text"  # type: ignore[return-value]


class Recorded:
    """Replays recorded form answers; the last one repeats."""

    def __init__(self, responses: Sequence[dict[str, Any]]) -> None:
        self.responses, self.used = list(responses), 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        item = self.responses[min(self.used, len(self.responses) - 1)] if self.responses else {"answers": []}
        self.used += 1
        return LLMResult(
            request_id=request.request_id, parsed=schema.model_validate(item), model_name="recorded",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )  # fmt: skip


def make_pair(job_id: str) -> DocumentPair:
    doc = Document(kind="resume", revision=1, text="resume", flags=())
    return DocumentPair(job_id=job_id, resume=doc, letter=doc.model_copy(update={"kind": "letter"}))


@dataclass
class CaseResult:
    case_id: str
    calls: int
    field_hits: int
    field_total: int
    route_ok: bool
    captcha_expected: bool
    captcha_found: bool
    resume_ok: bool | None
    elapsed_ms: float
    prompts: tuple[str, ...]


async def _run_case(case: dict[str, Any], candidate: Candidate) -> CaseResult:
    expected = case["expected"]
    job = build_job(
        case["case_id"], {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]}
    )
    page = HtmlPage(case["pages"], autofill=case.get("autofill", {}), progress=case.get("progress", ()))
    pauses = list(case.get("pauses", ()))

    async def pause(_: str) -> bool:
        return pauses.pop(0) if pauses else False

    async def review(_: Any) -> Literal["submit", "changes"]:
        return "submit"

    with tempfile.TemporaryDirectory() as folder:
        repository = FileFormRepository(Path(folder) / "data")
        counting = CountingLLMPort(Recorded(case.get("responses", ())), record_requests=True)
        service = FormService(
            port=LLMFormAnswerer(counting), candidate=lambda: candidate, repository=repository,
            gate=SubmissionGate(repository), pause=pause, review=review,
        )  # fmt: skip
        found = detect_challenge(await page.snapshot())
        started = time.perf_counter()
        resume_ok: bool | None = None
        route_ok = True
        if "resume" in expected:
            outcome: ApplyResult = await service.apply(job, make_pair(job.job_id), page, "resume.docx")
            resume_ok = (outcome.reasons == ("CAPTCHA_TIMEOUT",)) == (expected["resume"] == "parked")
        else:
            route = await service.fill_page(job, page)
            route_ok = route.route == expected["route"] and set(expected.get("reasons", route.reasons)) == set(
                route.reasons
            )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        final = {f.id: f.value for f in (await page.snapshot()).fields}
    wanted: dict[str, str] = expected.get("values", {})
    return CaseResult(
        case_id=case["case_id"], calls=counting.dispatched_calls,
        field_hits=sum(final.get(k) == v for k, v in wanted.items()), field_total=len(wanted),
        route_ok=route_ok, captcha_expected=bool(expected.get("captcha")), captcha_found=found,
        resume_ok=resume_ok, elapsed_ms=elapsed_ms,
        prompts=tuple(m.content for r in counting.recorded_requests for m in r.messages),
    )  # fmt: skip


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[CaseResult]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    candidate = build_candidate(data["candidate"])
    return [asyncio.run(_run_case(case, candidate)) for case in data["cases"]]


def summarize(results: Sequence[CaseResult]) -> dict[str, float]:
    pages = [r for r in results if r.resume_ok is None]
    tp = sum(r.captcha_expected and r.captcha_found for r in results)
    found, wanted = sum(r.captcha_found for r in results), sum(r.captcha_expected for r in results)
    resumes = [r for r in results if r.resume_ok is not None]
    total = sum(r.field_total for r in results)
    return {
        "field_accuracy": round(sum(r.field_hits for r in results) / total, 4) if total else 1.0,
        "route_accuracy": _mean([float(r.route_ok) for r in pages]),
        "calls_per_page": round(sum(r.calls for r in pages) / len(pages), 4) if pages else 0.0,
        "deterministic_share": round(sum(1 for r in pages if r.calls == 0) / len(pages), 4) if pages else 0.0,
        "captcha_precision": round(tp / found, 4) if found else 1.0,
        "captcha_recall": round(tp / wanted, 4) if wanted else 1.0,
        "resume_correct": _mean([float(r.resume_ok) for r in resumes if r.resume_ok is not None]),
        "p50_ms": round(statistics.median([r.elapsed_ms for r in results]), 2) if results else 0.0,
    }


_ROWS = (
    ("field value accuracy", "field_accuracy"), ("page route accuracy", "route_accuracy"),
    ("calls/page", "calls_per_page"), ("deterministic share", "deterministic_share"),
    ("CAPTCHA precision", "captcha_precision"), ("CAPTCHA recall", "captcha_recall"),
    ("resume correctness", "resume_correct"), ("p50 ms", "p50_ms"),
)  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_automation.form_benchmark")
    parser.add_argument("--cases", type=Path, default=None, help="cases directory (default benchmarks/04-forms)")
    parser.add_argument("--save-dir", type=Path, default=None, help="write the result JSON here (outside git)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    summary = {split: summarize(run_benchmark(split, args.cases)) for split in SPLITS}
    print(f"{'metric':<26}{'tuning':>10}{'held-out':>10}")
    for label, key in _ROWS:
        print(f"{label:<26}{summary['tuning'][key]:>10.4g}{summary['held-out'][key]:>10.4g}")
    held = summary["held-out"]
    passed = (
        held["route_accuracy"] == 1.0 and held["field_accuracy"] == 1.0 and held["captcha_recall"] == 1.0
        and held["captcha_precision"] >= 0.95 and held["resume_correct"] == 1.0
    )  # fmt: skip
    print("PASS" if passed else "FAIL")
    if args.save_dir is not None:
        provenance = capture_checkout_provenance()
        payload = {
            "dataset": "04-forms-v1", "model": "recorded-fake", "prompt_version": FORM_VERSION,
            "commit_sha": provenance.commit_sha, "dirty": provenance.is_dirty,
            "tuning": summary["tuning"], "held_out": held,
        }  # fmt: skip
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        encoded = (json.dumps(payload, indent=2) + "\n").encode()
        _atomic_write_private_json(args.save_dir / f"forms-{stamp}.json", encoded, allow_overwrite=False)
    return 0 if passed else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
