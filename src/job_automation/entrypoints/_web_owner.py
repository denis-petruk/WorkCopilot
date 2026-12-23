"""What the owner gives the page: the NVIDIA key, the résumé and the confirmed facts.

The rules for facts are the intake ones; this module only moves them between the page and the services.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pycountry

from job_automation.candidate.domain.intake import (
    ConfirmReadyCommand,
    IntakeReviewState,
    ReviewPatchCommand,
    UpfrontPersonalFactsCommand,
)
from job_automation.candidate.domain.models import (
    AmbiguityResolution,
    Candidate,
    ConflictResolution,
    Location,
    PersonalInfo,
    WorkAuthorization,
)
from job_automation.entrypoints import _intake, app
from job_automation.entrypoints._web_run import NotAllowed, plain_error
from job_automation.entrypoints.bootstrap import build_answer_store, build_intake_container, search_country
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.secrets.credentials import KeyringStore
from job_automation.infrastructure.storage.sqlite import private_directory
from job_automation.shared.errors import CandidateNotReadyError, DomainError, SendReviewRequiredError
from job_automation.shared.llm import LLMError

KEY_REF = "job-automation:nvidia_api_key"
KEY_ENV = "JOB_AGENT_NVIDIA_API_KEY"
_CHROME_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    "/opt/google/chrome/chrome",
)


def chrome_found() -> bool:
    return bool(shutil.which("google-chrome") or shutil.which("google-chrome-stable")) or any(
        Path(path).is_file() for path in _CHROME_PATHS
    )


class KeyHolder:
    """The key lives in the OS keychain (or only in this process); the page learns where, never what."""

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
        except Exception:  # no keychain on this computer: keep it in memory only
            self.where = "session"


def search_terms(title: str, location: str) -> tuple[str, str]:
    """The title and location typed on the page, checked."""
    title, location = title.strip(), location.strip()
    if not location or len(location) > 120 or len(title) > 120 or not (title + location).isprintable():
        raise NotAllowed("Tell it where, like CA, or Toronto, ON, CA.")
    parts = [part.strip() for part in location.split(",")]
    if len(parts) not in (1, 3) or not pycountry.countries.get(alpha_2=parts[-1].upper()):
        raise NotAllowed("Use two letters for the country, like CA, or write Toronto, ON, CA.")
    return title, location


def _state() -> tuple[Candidate, IntakeReviewState | None] | None:
    settings = AppSettings()
    if not (settings.app_data_root / "application.db").is_file():
        return None
    return build_intake_container(settings).service.get_active_state()


def status() -> dict[str, bool]:
    found = _state()
    return {"loaded": found is not None, "ready": found is not None and found[0].intake_status == "ready"}


def saved_answers() -> dict[str, Any]:
    rows = build_answer_store(AppSettings()).saved_answers()
    return {"answers": [{"scope": scope, "label": label, "value": value} for scope, label, value in rows]}


def change_answer(data: dict[str, Any]) -> None:
    """Replace or, when left blank, remove one answer that is already saved."""
    store = build_answer_store(AppSettings())
    scope, label, value = str(data["scope"]), str(data["label"]), str(data["value"]).strip()[:4000]
    if store.answer(scope, label) is None:
        raise NotAllowed("That answer is gone. Reload the page.")
    if value:
        store.save_answer(scope, label, value)
    else:
        store.forget_answer(scope, label)


def upload(
    data: bytes, owner_name: str, private_lines: list[str] | None = None, released_lines: list[str] | None = None,
) -> dict[str, list[str]] | None:
    """Load an uploaded PDF through the same path as `load`; the temporary copy is removed afterwards.

    Until ``private_lines`` is given nothing is sent: the lines to check are returned for the page.
    """
    owner_name = " ".join(owner_name.split())
    if not owner_name or len(owner_name) > 120 or not owner_name.isprintable():
        raise NotAllowed("Add your full name, the way your résumé has it.")
    if not data.startswith(b"%PDF-"):
        raise NotAllowed("Pick a PDF file.")
    settings = AppSettings()
    private_directory(settings.app_data_root)
    with tempfile.TemporaryDirectory(dir=settings.app_data_root) as folder:
        path = Path(folder) / "resume.pdf"
        path.write_bytes(data)
        try:
            app.load_resume(
                settings, path, owner_name=owner_name,
                private_lines=private_lines, released_lines=released_lines or (),
            )
        except SendReviewRequiredError as review:
            return {
                "sent": list(review.sent), "withheld": list(review.withheld), "links": list(review.links),
                "replaced": list(review.replaced),
            }
        except CandidateNotReadyError:
            pass  # saved; the review step shows what needs a check
        except (DomainError, LLMError, OSError, ValueError) as exc:
            print(f"web: resume_not_loaded {type(exc).__name__}", file=sys.stderr)
            raise NotAllowed(f"Couldn’t read that résumé. {plain_error(exc)}") from None
    return None


def _pending(review: IntakeReviewState | None) -> list[dict[str, Any]]:
    if review is None:
        return []
    items: list[dict[str, Any]] = [
        {
            "id": gap.gap_id, "type": "gap", "text": f"Please check: {gap.field_key} ({gap.reason}).",
            "options": [["acknowledge", "I have checked this"]],
        }
        for gap in review.gaps if gap.blocking
    ]
    items += [
        {
            "id": c.conflict_id, "type": "conflict",
            "text": f"{c.field_key}: you confirmed “{c.existing_value}”, the new résumé says “{c.incoming_value}”.",
            "options": [["keep_confirmed", "Keep mine"], ["accept_incoming", "Use the new one"]],
        }
        for c in review.conflicts if c.resolution_status == "pending"
    ]
    items += [
        {
            "id": a.ambiguity_id, "type": "ambiguity",
            "text": f"A {a.entity_kind} on the new résumé may repeat one you already have.",
            "options": [["merge_into_existing", "Same one"], ["create_new", "Different"], ["discard", "Ignore it"]],
        }
        for a in review.ambiguities if a.resolution_status == "pending"
    ]
    return items


def _authorization_row(entry: WorkAuthorization) -> dict[str, Any]:
    if entry.source == "resume_default":  # only a suggestion from the résumé address: the owner chooses
        return {"country": entry.country_code, "authorized": "", "sponsorship": "unknown", "suggested": True}
    return {
        "country": entry.country_code,
        "authorized": "yes" if entry.authorized else "no",
        "sponsorship": {True: "yes", False: "no", None: "unknown"}[entry.requires_sponsorship],
    }


def profile() -> dict[str, Any]:
    found = _state()
    if found is None:
        raise NotAllowed("Add your résumé first.")
    candidate, review = found
    info, facts = candidate.personal_info, candidate.application_profile
    location = info.location or Location()
    values = {key: getattr(info, attr) for key, attr in _intake._PERSONAL_ATTR.items()}
    values |= {"city": location.city, "country": location.country, "region": location.region}
    return {
        "revision": candidate.revision,
        "ready": candidate.intake_status == "ready",
        "fields": [
            {"key": key, "label": label, "value": str(values[key] or "")} for key, label in _intake._FIELDS
        ],
        "work_authorizations": [
            _authorization_row(a) for a in facts.work_authorizations
        ],
        "notice_period_days": facts.notice_period_days,
        "available_from": facts.available_from or "",
        "pronouns": facts.pronouns or "",
        "history": [f"{p.title}, {e.company}" for e in candidate.employment for p in e.positions],
        "projects": [p.name for p in candidate.projects],
        "education": [", ".join(filter(None, (e.program, e.institution))) for e in candidate.education],
        "skills": [s.name for s in candidate.skills],
        "pending": _pending(review),
        # no title is suggested: one phrase would narrow the search that an empty box does from the whole résumé
        "search": {"location": search_country(candidate)},
    }


def _authorizations(rows: list[dict[str, str]], current: list[WorkAuthorization]) -> list[WorkAuthorization]:
    known = {entry.country_code: entry for entry in current}
    out: dict[str, WorkAuthorization] = {}
    for row in rows:
        try:
            code = str(pycountry.countries.lookup(row["country"].strip()).alpha_2)
        except LookupError:
            raise NotAllowed("Where you can work: that country isn’t one it knows.") from None
        if row["authorized"] not in ("yes", "no"):
            raise NotAllowed("Where you can work: say yes or no for each country, or remove it.")
        old = known.get(code)
        out[code] = WorkAuthorization(
            country_code=code,
            authorized=row["authorized"] == "yes",
            requires_sponsorship={"yes": True, "no": False}.get(row["sponsorship"]),
            authorization_type=old.authorization_type if old else None,
            valid_until=old.valid_until if old else None,
            confirmed_at=datetime.now(UTC),
        )
    return list(out.values())


def _personal_values(info: PersonalInfo, fields: dict[str, Any]) -> dict[str, Any]:
    """The typed fields, parsed; a field that was empty and stays empty is left out."""
    location = info.location or Location()
    values: dict[str, Any] = {}
    invalid: list[str] = []
    for key, label in _intake._FIELDS:
        raw = str(fields.get(key, "")).strip()
        try:
            values[key] = _intake._parse_field(key, raw) if raw else None
        except (DomainError, ValueError):
            invalid.append(label)
    if invalid:
        raise NotAllowed("Take another look at: " + ", ".join(invalid) + ".")
    personal: dict[str, Any] = {
        attr: values[key]
        for key, attr in _intake._PERSONAL_ATTR.items()
        if values[key] is not None or getattr(info, attr) is not None
    }
    personal["location"] = location.model_copy(update={k: values[k] for k in ("city", "country", "region")})
    return personal


def _notice_days(typed: object) -> int:
    notice = str(typed or "0")
    if not notice.isdigit() or int(notice) > 730:
        raise NotAllowed("Notice period should be a number of days.")
    return int(notice)


def save_profile(form: dict[str, Any]) -> dict[str, Any]:
    """Save the corrected facts, apply the review choices and confirm the profile, all through the intake service."""
    service = build_intake_container(AppSettings()).service
    found = service.get_active_state()
    if found is None:
        raise NotAllowed("Add your résumé first.")
    candidate, _ = found
    if candidate.revision != form.get("revision"):
        raise NotAllowed("Your details changed in the meantime. Reload the page and check them again.")
    facts = candidate.application_profile
    personal = _personal_values(candidate.personal_info, form["fields"])
    notice = _notice_days(form.get("notice_period_days"))
    try:
        command = UpfrontPersonalFactsCommand.model_validate({
            "expected_revision": candidate.revision,
            "personal_info": PersonalInfo.model_validate(personal),
            "application_profile": {
                **facts.model_dump(),
                "work_authorizations": _authorizations(form["work_authorizations"], facts.work_authorizations),
                "notice_period_days": notice,
                "available_from": str(form.get("available_from", "")).strip() or None,
                "pronouns": str(form.get("pronouns", "")).strip() or None,
            },
        })
        saved = service.submit_upfront_facts(command)
        saved = _resolve(service, saved, form.get("choices") or {})
        service.confirm_candidate_ready(
            ConfirmReadyCommand(candidate_id=saved.candidate_id, expected_revision=saved.revision)
        )
    except CandidateNotReadyError:
        missing = service.get_active_state()
        names = missing[0].missing_required_fields() if missing else ()
        labels = ", ".join(name.rsplit(".", 1)[-1].replace("_", " ") for name in names)
        raise NotAllowed(
            f"Saved, but not ready yet. Still needed: {labels or 'the items marked Please check'}."
        ) from None
    except (DomainError, ValueError) as exc:
        raise NotAllowed(f"Not saved. {plain_error(exc)}") from None
    return profile()


def _resolve(service: Any, candidate: Candidate, choices: dict[str, str]) -> Candidate:
    state = service.get_active_state()
    review = state[1] if state is not None else None
    if review is None or not choices:
        return candidate
    command = ReviewPatchCommand(
        candidate_id=candidate.candidate_id,
        expected_revision=candidate.revision,
        acknowledge_gap_ids=tuple(g.gap_id for g in review.gaps if choices.get(g.gap_id) == "acknowledge"),
        conflict_resolutions=tuple(
            ConflictResolution.model_validate({"conflict_id": c.conflict_id, "action": choices[c.conflict_id]})
            for c in review.conflicts if choices.get(c.conflict_id)
        ),
        ambiguity_resolutions=tuple(
            AmbiguityResolution.model_validate({
                "ambiguity_id": a.ambiguity_id,
                "action": choices[a.ambiguity_id],
                "target_entity_id": a.candidate_entity_ids[0]
                if choices[a.ambiguity_id] == "merge_into_existing" else None,
            })
            for a in review.ambiguities if choices.get(a.ambiguity_id)
        ),
    )
    updated: Candidate = service.apply_review_edits(command)[0]
    return updated
