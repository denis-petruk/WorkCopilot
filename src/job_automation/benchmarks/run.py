"""Stage 07 benchmark (``python -m job_automation.bench 07-run``): offline end-to-end runs through `run`."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import statistics
import tempfile
import time
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from pypdf import PdfReader

from job_automation import job_search_cli
from job_automation.bench import stage_main
from job_automation.benchmarks.forms import CASES_ROOT as FORM_CASES
from job_automation.benchmarks.forms import HtmlPage, Recorded
from job_automation.benchmarks.match import _mean, _Search
from job_automation.benchmarks.tailor import build_candidate
from job_automation.config import AppSettings
from job_automation.infrastructure.documents.pdf_writer import render_resume_pdf
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.shared.llm import LLMPort, ModelRole

CASES_ROOT = Path(__file__).resolve().parents[3] / "benchmarks" / "07-run"
SPLITS = ("tuning", "held-out")
_BOARD = "https://www.indeed.com/viewjob?jk="
_CANDIDATE = json.loads((FORM_CASES / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["candidate"]


def _seed(db: SQLiteDatabase, case: dict[str, Any]) -> None:
    profile = {**_CANDIDATE["application_profile"], **{k: v for k, v in case.items() if k == "work_authorizations"}}
    candidate = build_candidate({**_CANDIDATE, "application_profile": profile})
    columns = {"candidate_id", "revision", "schema_version", "intake_status", "master_artifact_id", "confirmed_at"}
    with db.transaction() as con:  # a confirmed (ready) candidate as intake leaves it: artifact, row, review
        con.execute("INSERT INTO artifacts (artifact_id, kind, status, media_type, original_filename, sha256,"
                    " byte_size, rel_path, created_at, updated_at) VALUES ('art', 'master_resume', 'active',"
                    " 'text/plain', 'r.txt', ?, 1, 'artifacts/master/art.txt', 'now', 'now')", ("0" * 64,))
        con.execute("INSERT INTO candidates (candidate_id, schema_version, revision, intake_status, is_active,"
                    " master_artifact_id, payload_json, created_at, updated_at, confirmed_at) VALUES"
                    " (?, 3, 0, 'ready', 1, 'art', ?, 'now', 'now', '2026-01-01T00:00:00+00:00')",
                    (candidate.candidate_id, candidate.model_dump_json(exclude=columns)))
        con.execute("INSERT INTO intake_reviews VALUES (?, 0, 'art', 1, '[]', '[]', '[]', 'now')",
                    (candidate.candidate_id,))  # fmt: skip


def drive(case: dict[str, Any], root: Path) -> tuple[dict[str, Any], list[str]]:
    """One `run` with fake boards, pages and models; scripted terminal answers. Returns the report and the prompts."""
    db, items = SQLiteDatabase(root / "application.db"), {p["id"]: p for p in case["postings"]}
    db.apply_migrations()
    if (repo := SQLiteCandidateRepository(db)).get_active_candidate() is None:
        _seed(db, case)
    search = _Search(tuple(ProviderPosting(
        alias=JobAlias(source=JobSourceKey(provider="indeed", provider_job_id=p["id"]), url=_BOARD + p["id"]),
        facts=JobPostingFacts(title=p["title"], company=p["company"], work_mode="remote", remote_country_codes=("CA",)),
        description=p["description"], apply_url=p.get("apply_url"), requisition_id=p.get("requisition_id"),
    ) for p in case["postings"]))  # fmt: skip

    @contextlib.asynccontextmanager
    async def open_page(_: AppSettings, job: Any, __: str) -> AsyncIterator[tuple[HtmlPage, str]]:
        item = items[job.canonical_source.provider_job_id]
        yield HtmlPage(item["pages"], progress=item.get("progress", ())), "resume.docx"

    inputs, prompts = list(case["inputs"]), []

    def scripted(prompt: str = "") -> str:
        prompts.append(prompt)
        return inputs.pop(0) if inputs else ""

    args, settings = job_search_cli.build_parser().parse_args(["run", *case["args"]]), AppSettings(app_data_root=root)
    ports: dict[ModelRole, LLMPort] = {role: Recorded(items) for role, items in case["responses"].items()}
    with mock.patch("builtins.input", scripted), contextlib.redirect_stdout(io.StringIO()):
        report = asyncio.run(job_search_cli._run(args, settings, ports=ports, search_port=search, open_page=open_page))
    if found := repo.get_active_candidate():  # the saved work-authorization facts, for setup checks
        kept = {"work_authorizations": {"__all__": {"country_code", "authorized", "requires_sponsorship",
                                                    "confirmed_at"}}}  # fmt: skip
        (root / "profile.json").write_text(found[0].application_profile.model_dump_json(include=kept), encoding="utf-8")
    return report, prompts


def _overflowing_resume() -> str:
    """Synthetic résumé that is too long for one page at full size (four roles, six bullets each)."""
    lines = ["# Pat Doe", "pat@example.com | 555-0100", "", "## Skills", "Languages: Go, SQL", "", "## Experience"]
    for role in range(4):
        lines.append(f"**Engineer {role}**, Co{role} (20{10 + role} – 20{11 + role})")
        lines += [f"- R{role}B{bullet} " + "synthetic delivery detail " * 9 for bullet in range(6)]
    lines += ["", "## Projects"]
    for project in range(2):
        lines += [f"**Project{project}**", f"- P{project}B0 small thing"]
    return "\n".join(lines)


def _pdf_auto_fit() -> tuple[bool, float]:
    """Deterministic render (no model port): one page, lowest bullets trimmed, kept lines present."""
    started = time.perf_counter()
    data = render_resume_pdf(_overflowing_resume())
    pages = PdfReader(io.BytesIO(data)).pages
    text = "\n".join(page.extract_text() for page in pages)
    ok = (
        len(pages) == 1
        and all(f"R{role}B5 " not in text for role in range(4))
        and all(f"R{role}B{bullet} " in text for role in range(4) for bullet in range(3))
        and "Project1" in text
    )
    return ok, (time.perf_counter() - started) * 1000.0


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[dict[str, Any]]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    rows = []
    for case in data["cases"]:
        with tempfile.TemporaryDirectory() as folder:
            started = time.perf_counter()
            report, _ = drive(case, Path(folder).resolve())
        postings = [p for p in report["postings"] if "calls" in p]
        rows.append({
            "route_ok": [p["outcome"] for p in report["postings"]] == case["expected"]["outcomes"],
            "budget_ok": report["calls"]["total"] <= case["expected"]["max_calls"], "postings": len(postings),
            "calls": report["calls"]["total"], "ms": (time.perf_counter() - started) * 1000.0,
            "drafting_free": sum(p["calls"]["tailoring"] + p["calls"]["form"] == 0 for p in postings),
        })  # fmt: skip
    fitted, ms = _pdf_auto_fit()  # the pdf_auto_fit case: a row with no postings, no model calls
    rows.append({"route_ok": fitted, "budget_ok": True, "postings": 0, "calls": 0, "ms": ms, "drafting_free": 0})
    return rows


def summarize(rows: Sequence[dict[str, Any]]) -> dict[str, float]:
    postings = sum(r["postings"] for r in rows) or 1  # deterministic: decided with no drafting or form call
    return {
        "route_accuracy": _mean([float(r["route_ok"]) for r in rows]),
        "calls_within_budget": _mean([float(r["budget_ok"]) for r in rows]),
        "calls_per_posting": round(sum(r["calls"] for r in rows) / postings, 4),
        "deterministic_share": round(sum(r["drafting_free"] for r in rows) / postings, 4),
        "p50_ms": round(statistics.median([r["ms"] for r in rows]), 2) if rows else 0.0,
    }


_ROWS = tuple((k.replace("_", " "), k) for k in ("route_accuracy", "calls_within_budget", "calls_per_posting",
                                                "deterministic_share", "p50_ms"))  # fmt: skip


main = stage_main("07-run")
