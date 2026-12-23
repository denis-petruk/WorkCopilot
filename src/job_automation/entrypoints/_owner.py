"""What the owner gives the page: the NVIDIA key, the résumé, their contacts and the two legal answers.

Nothing here is sent before the owner presses the one button; until then the résumé is read by code only.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import pycountry

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.contacts import read_contacts, unplaced_lines
from job_automation.candidate.domain.identity import name_fields
from job_automation.candidate.domain.intake import (
    ConfirmReadyCommand,
    ReviewPatchCommand,
    UpfrontPersonalFactsCommand,
)
from job_automation.candidate.domain.models import (
    ApplicationProfile,
    Candidate,
    Location,
    PersonalInfo,
    WorkAuthorization,
    plausible_person_name,
)
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.entrypoints.bootstrap import (
    CallCounter,
    build_answer_store,
    build_intake_container,
    resume_decoder,
    search_country,
)
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import build_run_diary, code_of
from job_automation.infrastructure.secrets.credentials import KeyringStore
from job_automation.infrastructure.storage.sqlite import private_directory
from job_automation.shared.errors import (
    CandidateInvariantError,
    DomainError,
    OwnerNameRequiredError,
    SendReviewRequiredError,
)
from job_automation.shared.llm import LLMUnavailable
from job_automation.shared.threads import in_thread

KEY_REF: Final = "job-automation:nvidia_api_key"
KEY_ENV: Final = "JOB_AGENT_NVIDIA_API_KEY"
_CHROME_PATHS: Final = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    "/opt/google/chrome/chrome",
)
_FIELDS: Final = (
    ("name", "Name"), ("email", "Email"), ("phone_number", "Phone"), ("street", "Street"), ("unit", "Unit"),
    ("city", "City"), ("region", "Region"), ("postal_code", "Postal code"), ("country", "Country"),
)  # fmt: skip
_YES_NO: Final = {"yes": True, "no": False}


class NotAllowed(Exception):
    """A request that cannot be done now. The message is plain text for the owner."""


def plain_error(exc: BaseException) -> str:
    """A short explanation. Only a typed code or the error's type name is shown, never its free text."""
    if isinstance(exc, NotAllowed):
        return str(exc)
    if isinstance(exc, LLMUnavailable):
        return "NVIDIA didn’t answer. Try again in a few minutes."
    if str(exc) == "artifact:import_in_progress":
        return "It’s still reading your résumé. Give it a minute."
    code = code_of(str(exc))
    return f"Something went wrong ({code if code and ':' in code else type(exc).__name__})."


def chrome_found() -> bool:
    return bool(shutil.which("google-chrome") or shutil.which("google-chrome-stable")) or any(
        Path(path).is_file() for path in _CHROME_PATHS
    )


class KeyHolder:
    """The key lives in the OS password store (or only in this process); the page learns where, never what."""

    def __init__(self) -> None:
        self.where: str | None = None
        if AppSettings().nvidia_api_key.get_secret_value().strip():
            self.where = "environment"
            return
        try:
            saved = KeyringStore().get(KEY_REF)
        except Exception:  # any keyring backend may be missing or locked
            saved = None
        if saved:
            os.environ[KEY_ENV] = saved
            self.where = "keychain"

    def save(self, key: str) -> None:
        if not (16 <= len(key) <= 256 and key.isascii() and key.isprintable() and " " not in key):
            raise NotAllowed("That doesn’t look like an NVIDIA key. Copy the whole thing and paste it again.")
        os.environ[KEY_ENV] = key
        try:
            KeyringStore().set(KEY_REF, key)
            self.where = "keychain"
        except Exception:  # no password store on this computer: keep it in memory only
            self.where = "session"


@dataclass(frozen=True, slots=True, repr=False)
class Draft:
    """An uploaded résumé that only code has read so far."""

    data: bytes
    name: str  # empty: the owner has to say it
    info: PersonalInfo
    sent: tuple[str, ...] = ()  # exactly the lines the model would get
    kept: tuple[str, ...] = ()


def country_code(typed: str) -> str:
    try:
        return str(pycountry.countries.lookup(typed.strip()).alpha_2)
    except LookupError:
        raise NotAllowed("Which country is that? Write it out, like Canada.") from None


def _contacts(info: PersonalInfo) -> list[dict[str, str]]:
    place = info.location or Location()
    name = " ".join(part for part in (info.first_name, info.middle_name, info.last_name) if part)
    return [
        {"key": key, "label": label,
         "value": name if key == "name" else str(getattr(info if hasattr(info, key) else place, key) or "")}
        for key, label in _FIELDS
    ]  # fmt: skip


def _personal_info(typed: dict[str, Any], old: PersonalInfo) -> PersonalInfo:
    """The contacts as the owner left them on the page."""
    given = {key: " ".join(str(typed.get(key, "")).split())[:200] or None for key, _ in _FIELDS}
    words = tuple((given.pop("name") or "").split())
    if len(words) < 2 or not all(map(plausible_person_name, words)):
        raise NotAllowed("Add your full name, the way your résumé has it.")
    place = {key: value for key, value in given.items() if key in Location.model_fields}
    place["country"] = pycountry.countries.get(alpha_2=country_code(place["country"] or "")).name
    try:
        return PersonalInfo.model_validate({
            **old.model_dump(include={"preferred_name"}), **name_fields(words),
            "email": given["email"], "phone_number": given["phone_number"], "location": Location(**place),
        })  # fmt: skip
    except (CandidateInvariantError, ValueError):
        raise NotAllowed("Take another look at your email and phone.") from None


def _authorizations(rows: list[dict[str, str]], old: list[WorkAuthorization]) -> list[WorkAuthorization]:
    """The owner's answers, one pair per country. Nothing is assumed: an answer left open is refused."""
    known, answers = {entry.country_code: entry for entry in old}, {}
    for row in rows:
        code = country_code(row["country"])
        if row["authorized"] not in _YES_NO or row["sponsorship"] not in _YES_NO:
            raise NotAllowed("Answer both questions about working there. Only you can.")
        fact = {"authorized": _YES_NO[row["authorized"]], "requires_sponsorship": _YES_NO[row["sponsorship"]],
                "confirmed_at": datetime.now(UTC), "source": "human_confirmed"}
        new = WorkAuthorization(country_code=code, authorized=False, confirmed_at=datetime.now(UTC))
        answers[code] = known.get(code, new).model_copy(update=fact)
    if not answers:
        raise NotAllowed("Answer both questions about working there. Only you can.")
    return list(answers.values())


def _service() -> CandidateIntakeService:
    return build_intake_container(AppSettings()).service


def _saved() -> Candidate | None:
    if not (AppSettings().app_data_root / "application.db").is_file():
        return None
    found = _service().get_active_state()
    return found[0] if found is not None else None


class Owner:
    """The state behind the page's setup steps. One upload at a time, nothing while a search is running."""

    def __init__(self) -> None:
        self.key = KeyHolder()
        self.draft: Draft | None = None
        self.unplaced: tuple[str, ...] = ()  # résumé lines that found no place in the profile
        self.refresh()

    def refresh(self) -> None:
        found = _saved()
        self.candidate = None if found is None or found.needs_resume_review else found
        self.outdated = found is not None and self.candidate is None or (
            found is None and (AppSettings().app_data_root / "application.db").is_file()
            and build_intake_container(AppSettings()).repo.has_outdated_profile()
        )

    @property
    def step(self) -> str:
        """The one thing the page asks for now; ``ready`` means nothing."""
        if self.key.where is None:
            return "key"
        if self.draft is not None:
            return "check" if self.draft.name else "name"
        if self.candidate is None:
            return "resume"
        ready = self.candidate.intake_status == "ready"
        return "ready" if ready and confirmed_authorizations(self.candidate.application_profile) else "check"

    def upload(self, data: bytes) -> None:
        if self.key.where is None:
            raise NotAllowed("Add your NVIDIA key first.")
        if not data.startswith(b"%PDF-"):
            raise NotAllowed("Pick a PDF file.")
        try:
            found = read_contacts(resume_decoder(AppSettings()).decode(data, filename="resume.pdf").text)
        except (DomainError, ValueError) as exc:
            raise NotAllowed(f"Couldn’t read that résumé. {plain_error(exc)}") from None
        self.draft = Draft(data, "", self._with_saved(found.info))
        if found.name_certain:
            self.name(" ".join(p for p in (found.info.first_name, found.info.middle_name, found.info.last_name) if p))

    def _with_saved(self, info: PersonalInfo) -> PersonalInfo:
        """The contacts the new résumé leaves out stay as the owner last saved them."""
        if self.candidate is None:
            return info
        old = self.candidate.personal_info
        place = (old.location or Location()).model_dump()
        place |= (info.location or Location()).model_dump(exclude_none=True)
        known = info.model_dump(exclude_none=True, exclude={"location"})
        return old.model_copy(update={**known, "location": Location(**place)})

    def name(self, typed: str) -> None:
        """The name to take out of the résumé: read from it with certainty, or typed by the owner."""
        if self.draft is None:
            raise NotAllowed("Upload your résumé first.")
        name = " ".join(typed.split())[:120]
        private_directory(AppSettings().app_data_root)
        try:
            asyncio.run(self._ingest(_service(), self.draft.data, name, None))
        except SendReviewRequiredError as review:  # always, because nobody has checked the lines yet
            info = self.draft.info.model_copy(update=dict(name_fields(tuple(name.split()))))
            self.draft = Draft(self.draft.data, name, info, review.sent, review.withheld)
        except OwnerNameRequiredError:
            if name:
                raise NotAllowed("That name isn’t in your résumé. Write it the way it’s spelled there.") from None

    @staticmethod
    async def _ingest(
        service: CandidateIntakeService, data: bytes, name: str, private: list[str] | None
    ) -> Candidate:
        found = service.get_active_state()
        return (await service.ingest_and_extract_resume(
            raw_bytes=data, filename="resume.pdf", expected_revision=found[0].revision if found else None,
            owner_name=name or None, private_lines=private,
        ))[0]  # fmt: skip

    def details(self) -> dict[str, Any]:
        """What the check screen and "my details" show."""
        candidate, draft = self.candidate, self.draft
        info = draft.info if draft else candidate.personal_info if candidate else PersonalInfo()
        facts = confirmed_authorizations(candidate.application_profile) if candidate else []
        spoken = {True: "yes", False: "no", None: ""}
        rows = [
            {"country": pycountry.countries.get(alpha_2=fact.country_code).name,
             "authorized": spoken[fact.authorized], "sponsorship": spoken[fact.requires_sponsorship]}
            for fact in facts
        ]  # fmt: skip
        country = (info.location.country if info.location else None) or ""
        rows.sort(key=lambda row: row["country"].casefold() != country.casefold())  # where they live comes first
        if not rows or rows[0]["country"].casefold() != country.casefold():
            rows.insert(0, {"country": country, "authorized": "", "sponsorship": ""})
        return {
            "contacts": _contacts(info), "work": rows if self.step == "ready" else rows[:1],
            "sent": draft.sent if draft else (), "kept": draft.kept if draft else (),
            "history": self._history(), "unplaced": self.unplaced,
            "location": search_country(candidate) if candidate else "",
        }  # fmt: skip

    def _history(self) -> list[list[Any]]:
        found = self.candidate
        if found is None:
            return []
        schools = [", ".join(filter(None, (item.program, item.institution))) for item in found.education]
        return [
            ["Work", [f"{role.title}, {job.company}" for job in found.employment for role in job.positions]],
            ["Projects", [project.name for project in found.projects]],
            ["Education", schools],
            ["Skills", [", ".join(skill.name for skill in found.skills)]],
        ]

    def check(self, form: dict[str, Any]) -> tuple[PersonalInfo, list[WorkAuthorization]]:
        """The typed details, or ``NotAllowed``: checked before anything starts."""
        old = self.candidate
        info = _personal_info(form["contacts"], old.personal_info if old else PersonalInfo())
        before = confirmed_authorizations(old.application_profile) if old else []
        work = _authorizations(form["work"], before)
        codes = {entry.country_code for entry in work}
        if country_code(info.location.country if info.location and info.location.country else "") not in codes:
            raise NotAllowed("Answer both questions for the country you live in.")
        if self.step != "ready":  # this screen asks about one country; the others stay as they were answered
            work += [entry for entry in before if entry.country_code not in codes]
        return info, work

    def change(self, form: dict[str, Any]) -> None:
        """Save changed contacts and answers of a profile that is already in use."""
        if self.step != "ready":
            raise NotAllowed("Finish the résumé step first.")
        asyncio.run(self.save(*self.check(form), []))

    async def save(self, info: PersonalInfo, work: list[WorkAuthorization], private: list[str]) -> None:
        """Read the uploaded résumé, if there is one, and store the owner's own answers with it as confirmed."""
        stopped = threading.Event()
        try:
            await in_thread(lambda: asyncio.run(self._save(info, work, private, stopped)))
        finally:
            stopped.set()
            self.refresh()

    async def _save(
        self, info: PersonalInfo, work: list[WorkAuthorization], private: list[str], stopped: threading.Event
    ) -> None:
        settings, draft, calls = AppSettings(), self.draft, CallCounter()
        service = build_intake_container(settings, calls=calls).service
        if draft is not None:
            try:
                await self._ingest(service, draft.data, draft.name, private)
            except Exception as exc:
                build_run_diary(settings).record_load(exc, model_calls=calls())
                raise
            build_run_diary(settings).record_load(None, model_calls=calls())
        if stopped.is_set():
            return  # the owner pressed Stop while it was read: the page still shows the check
        found = service.get_active_state()
        assert found is not None
        profile: ApplicationProfile = found[0].application_profile.model_copy(update={"work_authorizations": work})
        saved = service.submit_upfront_facts(UpfrontPersonalFactsCommand(
            personal_info=info, application_profile=profile, expected_revision=found[0].revision
        ))  # fmt: skip
        review = service.get_active_state()
        gaps = tuple(gap.gap_id for gap in review[1].gaps if gap.blocking) if review and review[1] else ()
        if gaps:  # parts the reader could not place: they are left out of the profile, never guessed
            saved = service.apply_review_edits(ReviewPatchCommand(
                candidate_id=saved.candidate_id, expected_revision=saved.revision, acknowledge_gap_ids=gaps
            ))[0]  # fmt: skip
        ready = service.confirm_candidate_ready(
            ConfirmReadyCommand(candidate_id=saved.candidate_id, expected_revision=saved.revision)
        )
        if draft is not None:
            text = resume_decoder(settings).decode(draft.data, filename="resume.pdf").text
            self.draft, self.unplaced = None, unplaced_lines(text, ready)


def search_terms(title: str, location: str, candidate: Candidate | None) -> tuple[str, str]:
    """The optional title and place typed on the page, checked. Empty means: from the résumé."""
    title, location = title.strip(), location.strip()
    if len(location) > 120 or len(title) > 120 or not (title + location).isprintable():
        raise NotAllowed("That’s too long. A job title and a place are enough.")
    if location:
        parts = [part.strip() for part in location.split(",")]
        if len(parts) not in (1, 3) or not pycountry.countries.get(alpha_2=parts[-1].upper()):
            raise NotAllowed("Use two letters for the country, like CA, or write Toronto, ON, CA.")
        answered = confirmed_authorizations(candidate.application_profile) if candidate else []
        if parts[-1].upper() not in {fact.country_code for fact in answered}:
            raise NotAllowed("Say first if you can work there. It’s under “Change my details”.")
    return title, location


def saved_answers() -> list[dict[str, str]]:
    """General answers from earlier versions; they still fill forms and can be changed or removed."""
    rows = build_answer_store(AppSettings()).saved_answers()
    return [{"scope": scope, "label": label, "value": value} for scope, label, value in rows]


def change_answer(scope: str, label: str, value: str) -> None:
    store, value = build_answer_store(AppSettings()), value.strip()[:4000]
    if store.answer(scope, label) is None:
        raise NotAllowed("That answer is gone. Reload the page.")
    if value:
        store.save_answer(scope, label, value)
    else:
        store.forget_answer(scope, label)
