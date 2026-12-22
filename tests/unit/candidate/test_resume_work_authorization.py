"""S44B-01/02: home-country work authorization default recorded on résumé load."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.intake import DecodedDocument, ExtractedResume, IntakeReviewState, PendingArtifact
from job_automation.candidate.domain.models import ApplicationProfile, Candidate, Location, WorkAuthorization
from job_automation.candidate.domain.work_auth import confirmed_authorizations, with_home_work_authorization
from job_automation.candidate.ports import (
    ArtifactStorePort,
    CandidateRepository,
    DocumentDecoderPort,
    ResumeExtractionPort,
)
from job_automation.forms.domain.fill import expected
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import profile_facts
from tests.support.sample_data import build_candidate, sample_forms_candidate

_NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
_EARLIER = datetime(2026, 1, 1, tzinfo=UTC)


def _auth(code: str, source: str = "human_confirmed", facts: dict[str, object] | None = None) -> WorkAuthorization:
    data: dict[str, object] = {"authorized": True, "requires_sponsorship": False, **(facts or {})}
    return WorkAuthorization.model_validate(
        {"country_code": code, "source": source, "confirmed_at": _EARLIER, **data}
    )


def _candidate(country: str | None, *auths: WorkAuthorization) -> Candidate:
    base = build_candidate(sample_forms_candidate())
    location = None if country is None else Location(city="Somewhere", country=country)
    return base.model_copy(
        update={
            "personal_info": base.personal_info.model_copy(update={"location": location}),
            "application_profile": ApplicationProfile(work_authorizations=list(auths)),
        }
    )


def _facts(candidate: Candidate) -> list[tuple[str, bool, bool | None, str]]:
    return [
        (e.country_code, e.authorized, e.requires_sponsorship, e.source)
        for e in candidate.application_profile.work_authorizations
    ]


@pytest.mark.parametrize("country", ["Canada", "CA", "CAN"])
def test_canadian_address_records_resume_default(country: str) -> None:  # S44B-01
    updated = with_home_work_authorization(_candidate(country), _NOW)
    assert _facts(updated) == [("CA", True, False, "resume_default")]


@pytest.mark.parametrize("country", [None, "Atlantis", "Ontario"])
def test_unresolvable_country_records_nothing(country: str | None) -> None:  # S44B-02
    assert _facts(with_home_work_authorization(_candidate(country), _NOW)) == []


def test_unresolvable_country_drops_stale_default() -> None:  # S44B-02
    updated = with_home_work_authorization(_candidate("Atlantis", _auth("CA", "resume_default")), _NOW)
    assert _facts(updated) == []


@pytest.mark.parametrize("override", [{"requires_sponsorship": True}, {"authorized": False}])
def test_human_confirmed_entry_is_never_changed(override: dict[str, object]) -> None:  # S44B-02
    candidate = _candidate("Canada", _auth("CA", facts=override))
    assert with_home_work_authorization(candidate, _NOW) == candidate


def test_move_replaces_stale_default_and_keeps_confirmed_entries() -> None:  # S44B-02
    us = _auth("US", facts={"requires_sponsorship": True})
    candidate = _candidate("United Kingdom", _auth("CA", "resume_default"), us)
    updated = with_home_work_authorization(candidate, _NOW)
    assert _facts(updated) == [("US", True, True, "human_confirmed"), ("GB", True, False, "resume_default")]


# Minimal ports for one ingest through CandidateIntakeService (no model, no disk).
class _Decoder(DocumentDecoderPort):
    def __init__(self, text: str) -> None:
        self._text = text

    def decode(self, raw_bytes: bytes, *, filename: str, media_type: str | None = None) -> DecodedDocument:
        return DecodedDocument(self._text, "txt", "text/plain", f"sha-{len(raw_bytes)}", filename)


class _Artifacts(ArtifactStorePort):
    @contextmanager
    def import_lock(self) -> Iterator[bool]:
        yield True

    def write_reserved_artifact(self, artifact: PendingArtifact, raw_bytes: bytes) -> None:
        return None

    def delete_staged_or_orphan(self, artifact_id: str, rel_path: str) -> None:
        return None

    def cleanup_orphan_files(self, *, is_referenced: Callable[[str, str], bool], now: datetime) -> int:
        return 0


class _Extractor(ResumeExtractionPort):
    async def extract(self, text: str) -> ExtractedResume:
        return ExtractedResume.model_validate({"first_name": "Pat", "last_name": "Doe"})


class _Repo(CandidateRepository):
    def __init__(self) -> None:
        self.candidate: Candidate | None = None
        self.review: IntakeReviewState | None = None
        self.shas: dict[str, str] = {}

    def get_active_candidate(self) -> tuple[Candidate, IntakeReviewState | None] | None:
        return None if self.candidate is None else (self.candidate, self.review)

    def get_artifact_sha256(self, artifact_id: str) -> str | None:
        return self.shas.get(artifact_id)

    def reserve_pending_artifact(self, artifact: PendingArtifact) -> None:
        self.shas[artifact.artifact_id] = artifact.sha256

    def delete_pending_artifact(self, artifact_id: str) -> None:
        self.shas.pop(artifact_id, None)

    def upsert_upfront_candidate(
        self, candidate: Candidate, review: IntakeReviewState, *, expected_revision: int | None
    ) -> Candidate:
        raise AssertionError("not used")

    def commit_intake_result(
        self,
        *,
        candidate: Candidate,
        review: IntakeReviewState,
        promote_artifact_id: str | None,
        expected_revision: int | None,
        now: datetime,
    ) -> Candidate:
        self.candidate = candidate.model_copy(update={"revision": (expected_revision or 0) + 1})
        self.review = review
        return self.candidate

    def save_review_update(
        self, *, candidate: Candidate, review: IntakeReviewState, expected_revision: int
    ) -> Candidate:
        raise AssertionError("not used")

    def reconcile_orphan_artifacts(self, store: ArtifactStorePort, *, now: datetime) -> int:
        return 0


def _load(repo: _Repo, text: str, revision: int | None) -> Candidate:
    service = CandidateIntakeService(
        decoder=_Decoder(text), artifact_store=_Artifacts(), extractor=_Extractor(), repository=repo,
        clock=lambda: _NOW,
    )
    job = service.ingest_and_extract_resume(
        private_lines=(), raw_bytes=text.encode(), filename="cv.txt", expected_revision=revision
    )
    return asyncio.run(job)[0]


_RESUME = "Pat Doe\nToronto, ON, Canada · +1 416-555-0100 · pat@example.test\n\nEXPERIENCE\nAcme Corp\n"


def test_load_records_home_default_and_later_load_keeps_override() -> None:  # S44B-01, S44B-02
    repo = _Repo()
    saved = _load(repo, _RESUME, None)
    assert saved.personal_info.location is not None and saved.personal_info.location.country == "Canada"
    assert _facts(saved) == [("CA", True, False, "resume_default")]

    override = _auth("CA", facts={"requires_sponsorship": True})
    repo.candidate = saved.model_copy(
        update={"application_profile": ApplicationProfile(work_authorizations=[override])}
    )
    again = _load(repo, _RESUME + "SKILLS\nPython\n", saved.revision)  # a different document
    assert _facts(again) == [("CA", True, True, "human_confirmed")]


def test_the_resume_country_is_a_suggestion_that_nothing_uses() -> None:
    candidate = with_home_work_authorization(_candidate("Canada"), _NOW)
    field = FormField(id="f", label="Are you legally authorized to work in Canada?", kind="select",
                      options=("Yes", "No"), required=True)  # fmt: skip

    assert confirmed_authorizations(candidate.application_profile) == []
    assert expected(candidate, field) is None and profile_facts(candidate).authorizations == ()
    assert [e.country_code for e in candidate.application_profile.work_authorizations] == ["CA"]  # still offered
