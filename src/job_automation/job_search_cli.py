"""Run local job search, preferences and preparation through safe metadata output."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import stat
import sys
import warnings
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal, NoReturn, TypeVar

import docx
from pydantic import BaseModel, ValidationError

from job_automation.bootstrap import (
    FormsContainer,
    JobSearchContainer,
    TailoringContainer,
    build_forms_container,
    build_job_search_container,
    build_resolve_service,
    build_tailoring_container,
)
from job_automation.config import AppSettings
from job_automation.forms.page import PagePort
from job_automation.forms.service import ApplyResult
from job_automation.infrastructure.credentials import KeyringStore
from job_automation.jobs.contracts import JobSearchResultEntry, ListJobResults, RunJobSearch
from job_automation.jobs.models import Job, JobPreferencesPayload
from job_automation.resolve.service import Parked, PoolJob, Question, Report, ResolveService
from job_automation.shared.errors import ArtifactSizeLimitError, DomainError
from job_automation.tailoring.documents import DocumentPair
from job_automation.tailoring.service import Decision

_Command = TypeVar("_Command", bound=BaseModel)
_INPUT_LIMIT = 1_048_576


class _PrivateInputParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse can embed rejected values in its error text.
        self.print_usage(sys.stderr)
        self.exit(2, "search: invalid_arguments\n")


def _revision(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive revision")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = _PrivateInputParser(
        prog="python -m job_automation.job_search_cli",
        description="Manage saved job searches and prepare eligible vacancies.",
        allow_abbrev=False,
    )
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("preferences-create", "preferences-replace"):
        entry = actions.add_parser(action, allow_abbrev=False)
        source = entry.add_mutually_exclusive_group(required=True)
        source.add_argument("--input-file", type=Path, help="Read a private local JSON file.")
        source.add_argument("--json-stdin", action="store_true", help="Read JSON from stdin.")
        source.add_argument("--prompt", action="store_true", help="Enter JSON with terminal echo disabled.")
        if action == "preferences-replace":
            entry.add_argument("--preferences-id", required=True)
            entry.add_argument("--expected-revision", type=_revision, required=True)
    for action in ("preferences-show", "results"):
        entry = actions.add_parser(action, allow_abbrev=False)
        entry.add_argument("--preferences-id", required=True)
    actions.add_parser("preferences-list", allow_abbrev=False)
    search = actions.add_parser("search", allow_abbrev=False)
    search.add_argument("--preferences-id", required=True)
    search.add_argument("--expected-revision", type=_revision, required=True)
    resume = actions.add_parser("resume-search", allow_abbrev=False)
    resume.add_argument("--preferences-id", required=True)
    resume.add_argument("--expected-revision", type=_revision, required=True)
    resume.add_argument("--run-id", required=True)
    tailor = actions.add_parser("tailor", allow_abbrev=False, help="Draft and review documents for advancing results.")
    tailor.add_argument("--preferences-id", required=True)
    review = actions.add_parser("document-review", allow_abbrev=False, help="Show or set the persisted review setting.")
    review.add_argument("--set", choices=("on", "off"), default=None)
    apply = actions.add_parser("apply", allow_abbrev=False, help="Fill and submit approved postings.")
    apply.add_argument("--preferences-id", required=True)
    resolve = actions.add_parser("resolve", allow_abbrev=False, help="Finish selected parked postings and report.")
    resolve.add_argument("--preferences-id", required=True)
    final = actions.add_parser("final-review", allow_abbrev=False, help="Show or set the final submission review.")
    final.add_argument("--set", choices=("on", "off"), default=None)
    return parser


async def _terminal_review(pair: DocumentPair) -> Decision:
    """Show both documents and pause the run until the operator decides."""
    print(f"\n=== RESUME (r{pair.resume.revision}) flags={list(pair.resume.flags)} ===\n{pair.resume.text}")
    print(f"\n=== LETTER (r{pair.letter.revision}) flags={list(pair.letter.flags)} ===\n{pair.letter.text}\n")
    while True:
        choice = input("[a]pprove, change [r]esume, change [l]etter: ").strip().lower()[:1]
        if choice == "a":
            return Decision("approve")
        if choice in ("r", "l"):
            return Decision("revise", "resume" if choice == "r" else "letter", input("What should change? ").strip())


async def _terminal_pause(reason: str) -> bool:
    """Freeze the whole run for the human. Mailbox authorization stores an app password in the Keychain."""
    if reason == "MAIL_AUTHORIZATION":
        user = AppSettings().mail_user
        secret = getpass.getpass(f"First-time mailbox access: app password for {user} (blank to cancel): ")
        if secret:
            KeyringStore().set(f"job-automation:mail:{user}", secret)
        return bool(secret)
    prompt = "Complete the verification in the open window, then press Enter (q to give up): "
    try:
        answer = await asyncio.wait_for(asyncio.to_thread(input, prompt), timeout=900)
    except TimeoutError:
        return False
    return answer.strip().lower() != "q"


async def _terminal_final_review(rows: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
    print("\n=== FINAL REVIEW ===\n" + "\n".join(f"{label}: {value}" for label, value in rows))
    while True:
        choice = input("[y]es submit, [c]hange (edit the open page, then it is re-checked): ").strip().lower()[:1]
        if choice in ("y", "c"):
            return "submit" if choice == "y" else "changes"


def _resume_file(root: Path, job_id: str, text: str) -> str:
    """The approved résumé text as a .docx the browser can upload."""
    path = root / "documents" / job_id / "resume.docx"
    document = docx.Document()
    for line in text.splitlines():
        document.add_paragraph(line.lstrip("# "))
    document.save(str(path))
    return str(path)


@asynccontextmanager
async def _browser(settings: AppSettings, job: Job, resume_text: str) -> AsyncIterator[tuple[PagePort, str]]:
    """The job's page in a persistent browser profile plus its résumé file; closed on exit."""
    from job_automation.infrastructure.browser.playwright_page import PlaywrightPage  # noqa: PLC0415

    page, runtime = await PlaywrightPage.launch(job.aliases[0].url, settings.app_data_root / "browser_profile")
    try:
        yield page, _resume_file(settings.app_data_root, job.job_id, resume_text)
    finally:
        await page.page.context.close()
        await runtime.stop()


async def _apply_all(
    settings: AppSettings, forms: FormsContainer, documents: TailoringContainer, jobs: list[Job]
) -> list[ApplyResult]:
    results: list[ApplyResult] = []
    for job in jobs:
        stored = documents.repo.latest(job.job_id)
        if stored is None:
            continue
        async with _browser(settings, job, stored[0].resume.text) as (page, path):
            results.append(await forms.service.apply(job, stored[0], page, path))
    return results


def _terminal_select(parked: Sequence[Parked]) -> set[str]:
    for number, item in enumerate(parked, 1):
        print(f"{number}. {item.job.posting.title} at {item.job.posting.company}: {', '.join(item.questions)}")
    raw = input("Finish which? (numbers separated by commas, 'all', blank for none): ").strip().lower()
    picked = {int(n) for n in raw.replace(" ", "").split(",") if n.isdigit()}
    return {p.job.job_id for i, p in enumerate(parked, 1) if raw == "all" or i in picked}


def _terminal_ask(question: Question) -> str:
    return input(f"[{question.scope}] {question.label} ")


def _resolve_inputs(
    results: ListJobResults, forms: FormsContainer, documents: TailoringContainer
) -> tuple[list[Parked], list[PoolJob], list[str]]:
    """Parked postings with their saved documents, plus applied jobs and close matches as the recommendation pool."""
    jobs = {job.job_id: job for job in results.prepared}
    parked: list[Parked] = []
    pool: list[PoolJob] = []
    countries: list[str] = []
    for entry in results.ready:
        job, record = jobs.get(entry.job_id), forms.repo.parked(entry.job_id)
        stored = documents.repo.latest(entry.job_id)
        if job is None:
            continue
        if record is not None and stored is not None:
            parked.append(Parked(job, stored[0], tuple(record.get("questions", ())), entry.gaps))
        elif entry.route == "close" or forms.repo.attempt(entry.job_id) == "applied":
            pool.append(PoolJob(entry.job_id, job.posting.title, entry.gaps))
            if entry.route == "close" and entry.eligibility == "unknown" and job.requirements is not None:
                countries += [a.country_code for a in job.requirements.requirements.administrative if a.country_code]
    return parked, pool, countries


async def _resolve(
    settings: AppSettings, service: ResolveService, inputs: tuple[list[Parked], list[PoolJob], list[str]]
) -> Report:
    @asynccontextmanager
    async def session(item: Parked) -> AsyncIterator[tuple[PagePort, str]]:
        async with _browser(settings, item.job, item.pair.resume.text) as opened:
            yield opened

    parked, pool, countries = inputs
    return await service.run(
        parked, select=_terminal_select, ask=_terminal_ask, session=session, pool=pool, close_countries=countries
    )


def _read_file(path: Path, limit: int) -> bytes:
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("search:invalid_source_file")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ArtifactSizeLimitError("search:input_byte_limit")
    return data


def _read_command(args: argparse.Namespace, model: type[_Command]) -> _Command:
    path: Path | None = args.input_file
    if path is not None:
        data: str | bytes = _read_file(path, _INPUT_LIMIT)
    elif args.prompt:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            data = getpass.getpass("JSON: ")
        if len(data.encode("utf-8")) > _INPUT_LIMIT:
            raise ArtifactSizeLimitError("search:input_byte_limit")
    else:
        data = sys.stdin.buffer.read(_INPUT_LIMIT + 1)
        if len(data) > _INPUT_LIMIT:
            raise ArtifactSizeLimitError("search:input_byte_limit")
    return model.model_validate_json(data)


def _results_payload(results: ListJobResults) -> dict[str, object]:
    prepared = {job.job_id: job for job in results.prepared}

    def entries(items: tuple[JobSearchResultEntry, ...]) -> list[dict[str, object]]:
        output: list[dict[str, object]] = []
        for entry in items:
            row: dict[str, object] = {
                "job_id": entry.job_id,
                "queue_position": entry.queue_position,
                "job_revision": entry.job_revision,
                "reason": entry.reason,
                "cache": entry.cache,
                "score": entry.score,
                "gaps": list(entry.gaps),
                "eligibility": entry.eligibility,
                "route": entry.route,
            }
            job = prepared.get(entry.job_id)
            if job is not None:
                posting = job.posting
                key = job.fingerprint.company if job.fingerprint and job.fingerprint.title == "apply-key" else None
                source = job.canonical_source
                row.update(
                    {
                        "identity": {"source": f"{source.provider}:{source.provider_job_id}", "apply_key": key},
                        "title": posting.title,
                        "company": posting.company,
                        "work_mode": posting.work_mode,
                        "posted_on": posting.posted_on.isoformat() if posting.posted_on else None,
                    }
                )
            output.append(row)
        return output

    return {
        "preferences_id": results.preferences_id,
        "preferences_revision": results.preferences_revision,
        "run_id": results.run_id,
        "phase": results.phase,
        "coverage": [item.model_dump(mode="json") for item in results.coverage],
        "expansion": [item.model_dump(mode="json") for item in results.expansion],
        "counts": {
            "ready": len(results.ready),
            "pending": len(results.pending),
            "unresolved": len(results.unresolved),
        },
        "ready": entries(results.ready),
        "pending": entries(results.pending),
        "unresolved": entries(results.unresolved),
    }


def _handoff_line(pair: DocumentPair) -> str:
    """The document references the form stage receives: job, revision and hash per document, never the text."""
    docs = (("resume", pair.resume), ("letter", pair.letter))
    refs = {kind: {"revision": doc.revision, "sha256": doc.sha256} for kind, doc in docs}
    return "HANDOFF " + json.dumps({"job_id": pair.job_id, **refs})


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    container: JobSearchContainer | None = None
    try:
        settings = AppSettings()
        container = build_job_search_container(settings)
        service = container.service
        if args.action == "preferences-create":
            preferences = service.create_preferences(_read_command(args, JobPreferencesPayload))
            print(json.dumps({"preferences_id": preferences.preferences_id, "revision": preferences.revision}))
            return 0
        if args.action == "preferences-replace":
            preferences = service.replace_preferences(
                args.preferences_id,
                args.expected_revision,
                _read_command(args, JobPreferencesPayload),
            )
            print(json.dumps({"preferences_id": preferences.preferences_id, "revision": preferences.revision}))
            return 0
        if args.action == "preferences-show":
            preferences = service.show_preferences(args.preferences_id)
            print(
                json.dumps(
                    {
                        "preferences_id": preferences.preferences_id,
                        "revision": preferences.revision,
                        "payload": preferences.payload.model_dump(mode="json"),
                    }
                )
            )
            return 0
        if args.action == "preferences-list":
            print(
                json.dumps(
                    {
                        "preferences": [
                            {
                                "preferences_id": item.preferences_id,
                                "revision": item.revision,
                                "title_count": len(item.payload.targets),
                                "scope_count": len(item.payload.scopes),
                            }
                            for item in service.list_preferences()
                        ]
                    }
                )
            )
            return 0
        if args.action == "search":
            outcome: RunJobSearch = asyncio.run(
                service.search_jobs(args.preferences_id, args.expected_revision)
            )
            print(outcome.model_dump_json())
            return 0
        if args.action == "resume-search":
            outcome = asyncio.run(
                service.resume_search(args.preferences_id, args.expected_revision, args.run_id)
            )
            print(outcome.model_dump_json())
            return 0
        if args.action in ("apply", "final-review", "resolve"):
            forms = build_forms_container(
                settings, container.db, pause=_terminal_pause, review=_terminal_final_review
            )
            if args.action == "final-review":
                if args.set is not None:
                    print(forms.gate.set_review(args.set == "on"))
                print(json.dumps({"final_review": forms.gate.reviewing()}))
                return 0
            if args.action == "resolve":
                inputs = _resolve_inputs(
                    service.list_results(args.preferences_id), forms, build_tailoring_container(settings, container.db)
                )
                report = asyncio.run(_resolve(settings, build_resolve_service(settings, container.db, forms), inputs))
                print(json.dumps({
                    "applied": list(report.applied), "skipped": {k: list(v) for k, v in report.skipped.items()},
                    "recommendations": [asdict(r) for r in report.recommendations],
                }))  # fmt: skip
                return 0
            if notice := forms.gate.notice():
                print(notice, file=sys.stderr)
            results = service.list_results(args.preferences_id)
            ready = {job.job_id: job for job in results.prepared}
            todo = [ready[e.job_id] for e in results.ready if e.route == "advance" and e.job_id in ready]
            done = asyncio.run(_apply_all(settings, forms, build_tailoring_container(settings, container.db), todo))
            print(json.dumps({r.status: list(r.reasons) for r in done}))
            return 0
        if args.action in ("tailor", "document-review"):
            documents = build_tailoring_container(settings, container.db)
            if args.action == "document-review":
                if args.set is not None:
                    documents.repo.set_document_review(args.set == "on")
                print(json.dumps({"document_review": documents.repo.document_review()}))
                return 0
            results = service.list_results(args.preferences_id)
            jobs = {job.job_id: job for job in results.prepared}
            items = [(jobs[e.job_id], e.route) for e in results.ready if e.route is not None and e.job_id in jobs]
            handed = asyncio.run(
                documents.service.deliver(items, _terminal_review, lambda pair: print(_handoff_line(pair)))
            )
            print(json.dumps({"handed_off": sum(d.status == "handed_off" for d in handed), "held": len(handed)}))
            return 0
        print(json.dumps(_results_payload(service.list_results(args.preferences_id))))
        return 0
    except DomainError as error:
        print(f"search: {type(error).__name__}", file=sys.stderr)
        return 1
    except (EOFError, getpass.GetPassWarning, OSError, ValidationError, ValueError):
        print("search: invalid_input", file=sys.stderr)
        return 1
    finally:
        if container is not None:
            container.close()


if __name__ == "__main__":
    raise SystemExit(main())
