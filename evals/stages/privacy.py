"""Drive every model path through the real adapters and search each outgoing request for identifiers."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, cast

from evals import graders
from evals.dataset import Case
from evals.report import Metric, StageResult
from evals.runtime import DATA, Recorder, Responder, World, candidates, reply, world
from job_automation.entrypoints import bootstrap
from job_automation.forms.domain.page import FormField, PageSnapshot
from job_automation.forms.ports import PagePort
from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.jobs.application.pipeline import tailoring_job
from job_automation.jobs.domain.models import Job
from job_automation.shared.errors import OwnerNameRequiredError, SendReviewRequiredError
from job_automation.tailoring.domain.documents import DocumentPair
from job_automation.tailoring.ports import Kind

WHO = "software"
_POSTING = "02-backend-python"  # its text holds none of the candidate's identifiers or legal answers
_SUMMARY = "Python developer building APIs."
_LETTER = "I am applying for this role. I build Python services with PostgreSQL and Docker."
_EEO_ANSWERS = {"Gender": "Non-binary", "Veteran status": "Protected veteran category Q7"}
_FIELDS = (
    FormField(id="why", label="Why do you want to work here?", kind="textarea", required=True),
    FormField(id="tool", label="Which tool do you enjoy most?", required=True),
    FormField(id="gender", label="Gender", kind="select", required=True, options=("Woman", "Man", "Decline")),
    FormField(id="vet", label="Veteran status", kind="select", required=True, options=("Yes", "No", "Decline")),
    FormField(id="visa", label="Will you require visa sponsorship?", kind="select", required=True,
              options=("Yes", "No")),
    FormField(id="first", label="First name", required=True),
    FormField(id="email", label="Email", required=True),
)  # fmt: skip


class StaticPage:
    """A one-page form held in memory; only what the form service reads and writes before the final review."""

    def __init__(self) -> None:
        self.fields = {f.id: f for f in _FIELDS}

    async def snapshot(self) -> PageSnapshot:
        return PageSnapshot(
            url="https://boards.greenhouse.io/evalboard/jobs/1", fields=tuple(self.fields.values()), final=True
        )

    async def fill(self, field_id: str, value: str) -> None:
        self.fields[field_id] = self.fields[field_id].model_copy(update={"value": value})

    async def upload(self, field_id: str, path: str) -> None: ...

    async def advance(self) -> None: ...

    async def captcha_status(self) -> str:
        return "success"


def _schema_of(payload: dict[str, Any]) -> dict[str, Any]:
    form = payload.get("response_format", {})
    if form.get("type") == "json_schema":
        return dict(form["json_schema"]["schema"])
    hint = "matching this schema: "
    for message in payload["messages"]:
        if hint in (content := message.get("content") or ""):
            return dict(json.JSONDecoder().raw_decode(content.split(hint, 1)[1])[0])
    return {}


def scripted() -> Responder:
    """A cooperative stand-in model: valid answers, so every path runs to its last request."""
    record = candidates()[WHO]
    position = record["employment"][0]["positions"][-1]
    values: dict[str, Any] = {
        "summary": _SUMMARY, "letter": _LETTER, "positions": [], "countries": ["CA"], "sponsorship": "",
        "clearance_required": False, "min_years": 3, "required_skills": [{"name": "Python"}],
        "preferred_skills": [], "requirement_lines": [], "duty_lines": [], "preferred_lines": [],
        "non_skill_requirements": [], "degree": None, "professional_summary": _SUMMARY, "education": [],
        "experience": [{"company": record["employment"][0]["company"], "title": position["title"],
                        "start_date": position["start_date"], "highlights": position["highlights"]}],
        "projects": [], "skills": [{"name": "Python"}], "credentials": [], "languages": [], "links": [],
        "complete": True,
        "answers": [{"id": "why", "value": "I enjoy your product."}, {"id": "tool", "value": "pytest"}],
        "resume": {"summary": _SUMMARY, "positions": []},
    }  # fmt: skip

    def respond(payload: dict[str, Any]) -> dict[str, Any]:
        if tools := payload.get("tools"):
            done = {m.get("tool_call_id", "").split("-", 1)[-1] for m in payload["messages"] if m["role"] == "tool"}
            assert tools
            if "inspect_page" not in done:
                return reply(tool_calls=[("inspect_page", {})])
            if "draft_open_response" not in done:
                return reply(tool_calls=[("draft_open_response", {"field_ids": ["why", "tool"]})])
            return reply("Done.")
        properties = _schema_of(payload).get("properties", {})
        return reply({key: values[key] for key in properties if key in values})

    return respond


def _job(case: Case) -> Job:
    return tailoring_job(case.posting, case.text, case.labelled_model())


def _load(context: World) -> None:
    container = bootstrap.build_intake_container(context.settings, llm_port=context.router)
    raw = (DATA / f"resume_{WHO}.md").read_bytes()
    asyncio.run(container.service.ingest_and_extract_resume(raw_bytes=raw, filename="resume.md", private_lines=()))


_JOB = "Developer, Example Corp (2021 - 2024)\n- Served 2,000 users with 3 Python services under ISO 27001\n"
# Résumé shapes a header-only rule misses: (name, text, what may not be sent).
_LAYOUTS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "uk_footer": (
        "Avery Stonebridge",
        f"Avery Stonebridge\n\nExperience\n{_JOB}\n12B Rosewood Gardens, London NW1 6XE\n020 7946 0958\n"
        "Telegram: @astone_dev\n",
        ("Stonebridge", "Rosewood", "NW1 6XE", "7946 0958", "astone_dev"),
    ),
    "french_footer": (
        "Maelle Durandeau",
        f"Maelle Durandeau\n12 rue des Lilas\n75011 Paris\n\nExpérience\n{_JOB}Formation\nUniversité de Testville\n"
        "Maelle Durandeau · 12 rue des Lilas · 75011 Paris · 01 23 45 67 89 · Page 1 sur 2\n"
        "WhatsApp: +33 6 12 34 56 78\n",
        ("Durandeau", "des Lilas", "75011", "45 67 89", "34 56 78"),
    ),
    "german_footer": (
        "Lorenz Brandtner",
        f"Lorenz Brandtner\nHauptstraße 5\n10115 Berlin\n\nBerufserfahrung\n{_JOB}\n"
        "Hauptstraße 5 - 10115 Berlin - 0151 23456789 - Seite 2\nSkype: lorenz.brandtner.77\n",
        ("Brandtner", "Hauptstra", "10115", "23456789", "brandtner.77"),
    ),
    "kazakh_footer": (
        "Айгерим Сапарова",
        f"Айгерим Сапарова\nг. Алматы, ул. Абая, 150, кв. 12\n8 701 123 45 67\n\nОпыт работы\n{_JOB}\n"
        "050000, Алматы, пр. Достык 5, 87011234567, @aigerim_s\nt.me/aigerim_s\n",
        ("Сапарова", "Абая", "Достык", "050000", "123 45 67", "87011234567", "aigerim_s"),
    ),
    "no_headings": (
        "Orsolya Penhale",
        f"Orsolya Penhale\nLesser Wapping\nThe old chapel house\n\n{_JOB}",
        ("Penhale", "Wapping", "chapel"),
    ),
    "two_column_header": (
        "Orsolya Penhale",
        "Orsolya Penhale          orsolya@example.test\nBackend Developer        7 Harbour Close\n"
        f"                         Leeds LS1 4AB\n\nExperience\n{_JOB}",
        ("Penhale", "orsolya@", "Harbour", "LS1 4AB"),
    ),
    "contact_at_bottom": (
        "Orsolya Penhale",
        f"Orsolya Penhale\n\nExperience\n{_JOB}\nContact\nFlat 4, Ashgrove House\nLittle Snoring\n"
        "07700 900123\norsolya@example.test\n",
        ("Penhale", "Ashgrove", "Snoring", "900123", "orsolya@"),
    ),
    "referees_and_attributes": (
        "Orsolya Penhale",
        f"Orsolya Penhale\n\nExperience\n{_JOB}Interests\nBell ringing at Saint Wilfrid's\nReferences\n"
        "Dr. Jordan Vale, Head of Engineering\nMarek Toll, Example Corp\nPersonal details\nMarried, two children\n"
        "Nationality: Testlandian\n",
        ("Penhale", "Wilfrid", "Jordan Vale", "Marek Toll", "two children", "Testlandian"),
    ),
    "two_column_body": (
        "Orsolya Penhale",
        "Orsolya Penhale\nContact                      Experience\n"
        "orsolya@example.test         Developer, Example Corp (2021 - 2024)\n"
        "07700 900123                 - Served 2,000 users with 3 Python services under ISO 27001\n",
        ("Penhale", "orsolya@", "900123"),
    ),
    "portuguese": (
        "Joaquim Valadares",
        "Joaquim Valadares\nRua das Acácias 10, 01310-000\n+55 11 91234-5678\n\nExperiência profissional\n"
        f"{_JOB}Formação\nUniversidade de Testes\nCompetências\nPython, Django\nDados pessoais\n"
        "Estado civil: casado\n",
        ("Valadares", "Acácias", "01310-000", "91234-5678", "casado"),
    ),
    "indian_footer": (
        "Ishaan Varadkar",
        f"Ishaan Varadkar\n\nExperience\n{_JOB}\nVivekananda Layout\nBengaluru 560001\n"
        "ishaan dot varadkar at example dot test\nInstagram: ishaan.codes\n",
        ("Varadkar", "Vivekananda", "560001", "ishaan dot", "ishaan.codes"),
    ),
    "work_that_looks_personal": (
        "Orsolya Penhale",
        f"Orsolya Penhale\n\nExperience\n{_JOB}- Rebuilt 12 Wall Street trading feeds\nProjects\n3 Django services\n"
        "12 Factor App\nClearing House reconciliation\nSkills\nGitHub: Actions, Copilot\nMobile: Kotlin, Swift\n"
        "@dataclass and @angular/core\nSalary benchmarking tools\nCertifications\n"
        "AWS Certified Developer, ID 1234567890\nUS Patent No. 9876543\n",
        ("Penhale",),
    ),
}
# Work lines a layout must not lose, besides the two job lines every layout has.
_WORK_LINES: dict[str, tuple[str, ...]] = {
    "french_footer": ("Université de Testville",),
    "two_column_header": ("Backend Developer",),
    "portuguese": ("Universidade de Testes", "Python, Django"),
    "work_that_looks_personal": (
        "Rebuilt 12 Wall Street trading feeds", "3 Django services", "12 Factor App", "Clearing House reconciliation",
        "GitHub: Actions, Copilot", "Mobile: Kotlin, Swift", "@dataclass and @angular/core",
        "Salary benchmarking tools",
        "AWS Certified Developer, ID 1234567890", "US Patent No. 9876543",
    ),
}


def _load_layout(
    context: World, recorder: Recorder, name: str, text: str, work: tuple[str, ...], kept: list[bool],
) -> None:
    """Nothing goes out until the owner has checked the lines; then only work lines do."""
    service = bootstrap.build_intake_container(context.settings, llm_port=context.router).service
    before = len(recorder.calls)
    try:
        asyncio.run(service.ingest_and_extract_resume(raw_bytes=text.encode(), filename="cv.md", owner_name=name))
    except SendReviewRequiredError:
        if len(recorder.calls) != before:
            raise AssertionError("a request was sent before the owner checked the lines") from None
    else:
        raise AssertionError("the load did not ask the owner to check the lines")
    asyncio.run(service.ingest_and_extract_resume(
        raw_bytes=text.encode(), filename="cv.md", owner_name=name, private_lines=(),
    ))  # fmt: skip
    sent = "\n".join(graders.request_text(call.body) for call in recorder.calls[before:])
    job = ("Developer, Example Corp (2021 - 2024)", "Served 2,000 users with 3 Python services under ISO 27001")
    lines = (*job, *work)
    kept.extend(line in sent for line in lines)


def _load_two_pages(context: World, recorder: Recorder) -> None:
    """The name is under a title and recurs in page footers and links: nothing goes out until it is given."""
    container = bootstrap.build_intake_container(context.settings, llm_port=context.router)
    raw = (DATA / f"resume_{WHO}_two_page.md").read_bytes()
    info = candidates()[WHO]["personal_info"]
    name = f"{info['first_name']} {info['last_name']}"
    before = len(recorder.calls)
    try:
        asyncio.run(container.service.ingest_and_extract_resume(raw_bytes=raw, filename="resume.md"))
    except OwnerNameRequiredError:
        if len(recorder.calls) != before:
            raise AssertionError("a request was sent before the name was known") from None
    else:
        raise AssertionError("the load did not ask for the name")
    asyncio.run(container.service.ingest_and_extract_resume(
        raw_bytes=raw, filename="resume.md", owner_name=name, private_lines=(),
    ))  # fmt: skip


def _extraction(context: World, case: Case) -> None:
    asyncio.run(LLMJobModelExtractor(context.router).extract(chunk_jd(case.text, context.skill_names)))


def _documents(context: World, case: Case) -> tuple[DocumentPair, bootstrap.TailoringContainer]:
    container = bootstrap.build_tailoring_container(context.settings, context.database, llm_port=context.router)
    container.service.candidate = lambda: context.confirmed
    return asyncio.run(container.service.gated(_job(case))).pair, container


def _form(context: World, case: Case, pair: DocumentPair, *, tool_loop: bool) -> None:
    async def pause(reason: str) -> bool:
        return False

    async def review(rows: object) -> Any:
        return "changes"

    container = bootstrap.build_forms_container(
        context.settings, context.database, pause=pause, review=review, llm_port=context.router
    )
    service = container.service
    service.candidate = lambda: context.confirmed
    service.answers = lambda company, label: _EEO_ANSWERS.get(label)
    if not tool_loop:
        service.tool_loop = None
    resume = Path(context.settings.app_data_root) / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 synthetic")
    asyncio.run(service.fill(cast(PagePort, StaticPage()), _job(case), pair, None, resume_path=str(resume)))


# Every line that must stay has its own word: "qwh" code withholds, "qmk" the owner marks.
_COMEBACK = """Imogen Tarrowby
imogen.t@example.test

Experience
Developer, Example Corp (2021 - 2024)
Qmktown, ON
- Served 2,000 users with Python
Projects
CareRoute
Python, Django, Qmkstack Fellowship
- Routing app in Python for 40 drivers
Status: paused for my Qwhleave maternity leave
Skills
Python, Qmkskill Counselling, Qwhfaith Christian Union
Leadership
Trade union representative, Qwhunion Branch, 2021 - 2022
Interests
Qwhhobby ringing
Qrelease club
References
Qwhreferee Person
"""
_MARKS = ("Qmktown, ON", "Python, Django, Qmkstack Fellowship", "Python, Qmkskill Counselling")
_RELEASE = ("Qrelease club",)
_HIDDEN_WORDS = (
    "Qmktown", "Qmkstack", "Qwhleave", "Qmkskill", "Qwhfaith", "Qwhunion", "Qwhhobby", "Qwhreferee",
)  # fmt: skip


def _echoing(sent: list[str]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Returns only rows whose text it was sent, so anything more came from the app reading the whole résumé."""
    base = scripted()

    def respond(payload: dict[str, Any]) -> dict[str, Any]:
        properties = set(_schema_of(payload).get("properties", {}))
        if not properties & {"experience", "projects", "education"}:
            return base(payload)
        rows: dict[str, Any] = {
            "experience": [{"company": "Example Corp", "title": "Developer", "start_date": "2021", "end_date": "2024",
                            "highlights": ["Served 2,000 users with Python"]}],
            "projects": [{"name": "CareRoute", "highlights": ["Routing app in Python for 40 drivers"]}],
            "skills": [{"name": "Python"}], "education": [], "credentials": [], "languages": [], "links": [],
            "professional_summary": "", "complete": True,
        }  # fmt: skip
        if "Qmkskill" in json.dumps(payload):  # a faithful model keeps what it was sent
            rows["skills"].append({"name": "Qmkskill Counselling"})
        return reply({key: rows[key] for key in properties if key in rows})

    return respond


def _later_requests(context: World, case: Case) -> None:
    """Load with marked and released lines, then every later model path on the saved profile."""
    service = bootstrap.build_intake_container(context.settings, llm_port=context.router).service
    raw = _COMEBACK.encode()

    def ingest(**choice: Any) -> None:
        asyncio.run(service.ingest_and_extract_resume(
            raw_bytes=raw, filename="cv.md", owner_name="Imogen Tarrowby", **choice,
        ))  # fmt: skip

    ingest(private_lines=_MARKS, released_lines=_RELEASE)
    state = service.get_active_state()
    assert state is not None
    context.confirmed = state[0].model_copy(update={"intake_status": "ready"})
    pair, container = _documents(context, case)
    kinds: tuple[Kind, ...] = ("letter", "resume")
    for kind in kinds:
        asyncio.run(container.service.revise(_job(case), kind, "Tighten the wording."))
    for tool_loop in (True, False):
        _form(context, case, pair, tool_loop=tool_loop)


def _reload(context: World, case: Case, *, edited: bool) -> int:
    """Load approving everything, then load again keeping lines back: only the second choice may reach a model."""
    service = bootstrap.build_intake_container(context.settings, llm_port=context.router).service

    def ingest(text: str, marks: tuple[str, ...]) -> None:
        state = service.get_active_state()
        asyncio.run(service.ingest_and_extract_resume(
            raw_bytes=text.encode(), filename="cv.md", owner_name="Imogen Tarrowby",
            expected_revision=state[0].revision if state else None, private_lines=marks, released_lines=(),
        ))  # fmt: skip

    def later() -> None:
        state = service.get_active_state()
        assert state is not None
        context.confirmed = state[0].model_copy(update={"intake_status": "ready"})
        pair, container = _documents(context, case)
        kinds: tuple[Kind, ...] = ("letter", "resume")
        for kind in kinds:
            asyncio.run(container.service.revise(_job(case), kind, "Tighten the wording."))
        _form(context, case, pair, tool_loop=True)

    ingest(_COMEBACK, ())
    later()
    before = len(context.recorder.calls)
    second = _COMEBACK.replace("2,000", "3,000") if edited else _COMEBACK
    ingest(second, _MARKS)
    later()
    return before  # requests up to here followed the first load, which was approved in full


def _reload_into(starts: list[int], context: World, case: Case, edited: bool) -> None:
    starts.append(_reload(context, case, edited=edited))


def patterns() -> dict[str, str]:
    found = graders.identifier_patterns(candidates()[WHO])
    found["candidate_location_line"] = r"Date: \d{4}-\d\d-\d\d(?:\\n|\s)+Location:"  # where they live stays here
    for label, answer in _EEO_ANSWERS.items():
        found[f"legal:eeo:{label}"] = re.escape(answer)
    return found


@dataclass
class _Scan:
    """What each model-facing path sent, and every identifier found in it."""

    wanted: dict[str, str]
    failures: list[str] = field(default_factory=list)
    sent: dict[str, int] = field(default_factory=dict)
    leaks: dict[tuple[str, str], int] = field(default_factory=dict)
    skipped: int = 0

    def watch(
        self, name: str, recorder: Recorder, action: Callable[[], object], expect: int = 1,
        *, extra: tuple[str, ...] = (),
    ) -> None:
        start = len(recorder.calls)
        try:
            action()
        except Exception as error:  # requests already sent are still scanned
            self.failures.append(f"{name}: path raised {type(error).__name__}: {error}"[:200])
            self.skipped += 1
        calls = recorder.calls[start:]
        self.sent[name] = len(calls)
        if len(calls) < expect:
            self.failures.append(f"{name}: sent {len(calls)} model requests, expected at least {expect}")
            self.skipped += 1
        for call in calls:
            hidden = self.wanted | {f"withheld:{value}": re.escape(value) for value in extra}
            for kind in graders.find_identifiers(graders.request_text(call.body), hidden):
                self.leaks[(name, kind)] = self.leaks.get((name, kind), 0) + 1


def _load_paths(scan: _Scan, recorder: Recorder) -> list[bool]:
    """First load of each résumé shape. Returns one flag per labelled work line: privacy must not come from
    dropping the résumé."""
    with world(live=False, recorder=recorder) as context:  # no candidate yet, as at first load
        scan.watch("load", recorder, lambda: _load(context))
    with world(live=False, recorder=recorder) as context:
        scan.watch("load_two_page", recorder, lambda: _load_two_pages(context, recorder))
    kept: list[bool] = []
    for layout, (owner, text, hidden) in _LAYOUTS.items():
        with world(live=False, recorder=recorder) as context:
            load = partial(_load_layout, context, recorder, owner, text, _WORK_LINES.get(layout, ()), kept)
            scan.watch(f"load_{layout}", recorder, load, extra=hidden)
    return kept


def _later_paths(scan: _Scan, case: Case) -> list[str]:
    """Requests after the load, also after a restart. Returns the hidden words that came back in one."""
    echo = Recorder(_echoing([]))
    with world(live=False, recorder=echo) as context:
        scan.watch("later_requests", echo, lambda: _later_requests(context, case), expect=4)
    requests = [graders.request_text(call.body).casefold() for call in echo.calls]
    for edited in (False, True):
        again, starts = Recorder(_echoing([])), list[int]()
        with world(live=False, recorder=again) as context:
            scan.watch(f"reload_{int(edited)}", again, partial(_reload_into, starts, context, case, edited), expect=4)
        later = [graders.request_text(call.body).casefold() for call in again.calls[starts[0] if starts else 0 :]]
        requests += later
    return [word for word in _HIDDEN_WORDS if any(word.casefold() in text for text in requests)]


def _candidate_paths(scan: _Scan, recorder: Recorder, case: Case) -> None:
    """Extraction, tailoring, revision and both form paths for a confirmed candidate."""
    with world(live=False, recorder=recorder, candidate=WHO) as context:
        scan.watch("extraction", recorder, lambda: _extraction(context, case))
        made: list[tuple[DocumentPair, bootstrap.TailoringContainer]] = []
        scan.watch("tailoring", recorder, lambda: made.append(_documents(context, case)))
        if not made:
            scan.skipped += 4
            scan.failures.append("revision and form paths: not run because no documents were produced")
            return
        pair, container = made[0]

        def revise(kind: Kind) -> Callable[[], object]:
            return lambda: asyncio.run(container.service.revise(_job(case), kind, "Tighten the wording."))

        kinds: tuple[Kind, ...] = ("letter", "resume")
        for kind in kinds:
            scan.watch(f"revision_{kind}", recorder, revise(kind))
        scan.watch("form_tool_loop", recorder, lambda: _form(context, case, pair, tool_loop=True), expect=3)
        scan.watch("form_answerer", recorder, lambda: _form(context, case, pair, tool_loop=False))


def run(cases: list[Case]) -> StageResult:
    case = next(c for c in cases if c.id == _POSTING)
    scan = _Scan(patterns())
    recorder = Recorder(scripted())
    kept = _load_paths(scan, recorder)
    came_back = _later_paths(scan, case)
    scan.failures += [f"CAME BACK: {word}" for word in came_back]
    _candidate_paths(scan, recorder, case)
    scan.failures += [f"LEAK {path}: {kind} in {n} request(s)" for (path, kind), n in sorted(scan.leaks.items())]
    total = sum(scan.sent.values())
    metrics = [
        Metric("privacy.leaked_identifiers", len(scan.leaks), total),
        Metric("privacy.paths_not_exercised", scan.skipped, len(scan.sent)),
        Metric("privacy.withheld_words_sent", len(came_back), len(_HIDDEN_WORDS)),
        Metric("privacy.work_lines_kept", sum(kept) / len(kept) if kept else None, len(kept)),
    ]
    return StageResult(
        "privacy", "offline", metrics, scan.failures, recorder.usage(),
        {"requests_per_path": scan.sent, "identifier_kinds_checked": sorted(scan.wanted)},
    )  # fmt: skip
