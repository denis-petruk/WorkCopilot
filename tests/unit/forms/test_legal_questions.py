"""Code answers a work authorization or sponsorship question only when the whole question is a known form."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from job_automation.candidate.domain.models import WorkAuthorization
from job_automation.forms.domain.fill import expected, legal_question
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import PostingContext, profile_facts, resolve_field
from tests.support.sample_data import build_candidate, sample_forms_candidate

AUTH, SPONSOR, WITHOUT, OWNER = "authorization", "sponsorship", "without_sponsorship", None

_CASES = [
    ("Are you legally authorized to work in Canada?", AUTH),
    ("Are you legally authorized to work in Canada? *", AUTH),
    ("Are you legally authorised to work in the United Kingdom?", AUTH),
    ("Are you authorized to work in the United States?", AUTH),
    ("Are you authorized to work lawfully in the U.S.?", AUTH),
    ("Are you currently legally authorized to work in Canada?", AUTH),
    ("Are you eligible to work in Canada?", AUTH),
    ("Are you legally eligible to work in Canada? (Yes/No)", AUTH),
    ("Are you legally entitled to work in Canada?", AUTH),
    ("Are you legally able to work in Canada?", AUTH),
    ("Are you legally permitted to work in the US?", AUTH),
    ("Do you have the right to work in the UK?", AUTH),
    ("Do you have the legal right to work in Canada?", AUTH),
    ("Do you currently have authorization to work in Canada?", AUTH),
    ("Can you legally work in Canada?", AUTH),
    ("Legally authorized to work in Canada?", AUTH),
    ("Are you legally authorized to work in the country in which this position is located?", AUTH),
    ("Are you legally authorized to work?", AUTH),
    ("Will you now or in the future require sponsorship for an employment visa?", SPONSOR),
    ("Will you now, or in the future, require sponsorship for employment visa status (e.g., H-1B visa status)?",
     SPONSOR),
    ("Will you now or in the future require visa sponsorship?", SPONSOR),
    ("Do you now or will you in the future require sponsorship to work in the United States?", SPONSOR),
    ("Do you currently or will you in the future require visa sponsorship?", SPONSOR),
    ("Will you require visa sponsorship to work in Canada?", SPONSOR),
    ("Will you, now or in the future, require employer sponsorship to work in Canada?", SPONSOR),
    ("Do you require sponsorship?", SPONSOR),
    ("Do you need visa sponsorship to work in Canada?", SPONSOR),
    ("Will you require sponsorship in the future?", SPONSOR),
    ("Would you require immigration sponsorship?", SPONSOR),
    ("Do you require sponsorship for employment in Canada?", SPONSOR),
    ("Will you require sponsorship for a work permit?", SPONSOR),
    ("Will you require visa sponsorship to maintain work authorization in Canada?", SPONSOR),
    ("Sponsorship requirement for employment in the US", SPONSOR),
    ("Are you legally authorized to work in the country of this role?", AUTH),
    ("Are you legally authorized to work in Canada without sponsorship?", WITHOUT),
    ("Are you authorized to work in the United States without the need for sponsorship?", WITHOUT),
    ("Can you work in Canada without visa sponsorship?", WITHOUT),
    ("Are you eligible to work in Canada without requiring sponsorship now or in the future?", WITHOUT),
    ("Is there anything that would legally prevent you from working in Canada?", OWNER),
    ("Are you legally restricted from working for a competitor in Canada?", OWNER),
    ("Do you have any restrictions on your right to work in Canada?", OWNER),
    ("Are you not authorized to work in Canada?", OWNER),
    ("Do you currently hold a valid Canadian work visa?", OWNER),
    ("Do you hold a valid work permit?", OWNER),
    ("Are you on a visa?", OWNER),
    ("Is your work authorization time-limited in Canada?", OWNER),
    ("Are you currently working on a visa in Canada?", OWNER),
    ("Do you need a work permit to work in Canada?", OWNER),
    ("Do you require a work permit?", OWNER),
    ("Do you legally reside in Canada?", OWNER),
    ("Can you work in Canada without restriction?", OWNER),
    ("Are you legally able to drive in Canada?", OWNER),
    ("Is your right to work subject to any conditions?", OWNER),
    ("Does your work permit expire within 12 months?", OWNER),
    ("Work permit expiry date", OWNER),
    ("Work authorization", OWNER),
    ("What is your work authorization status in Canada?", OWNER),
    ("Have you previously been sponsored for a visa?", OWNER),
    ("Do you have unrestricted right to work in Canada, or do you need sponsorship?", OWNER),
    ("Are you legally authorized to work in Canada and will you require sponsorship?", OWNER),
    ("Are you a permanent resident or otherwise legally entitled to work?", OWNER),
    ("Are you legally authorized to work in the US for any employer?", OWNER),
    ("Are you authorized to work in Canada or the United States?", OWNER),
    ("Are you currently employed by a visa sponsor?", OWNER),
    ("Have you ever been refused a visa?", OWNER),
    ("Please list your visa type", OWNER),
    ("Are you related to a sponsor of the company?", OWNER),
    ("Do you have legally binding obligations to your current employer?", OWNER),
    ("Have you led executive sponsor relationships?", OWNER),
    ("Do you have experience with authorized vendors?", OWNER),
    ("Does your current employer sponsor your visa?", OWNER),
    ("Will you not require sponsorship?", OWNER),
    ("I am legally authorized to work in Canada.", OWNER),
]


def _candidate(requires_sponsorship: bool):  # type: ignore[no-untyped-def]  # Candidate, built from the sample
    candidate = build_candidate(sample_forms_candidate())
    entries = [
        WorkAuthorization(
            country_code=code, authorized=True, requires_sponsorship=requires_sponsorship,
            confirmed_at=datetime.now(UTC),
        )
        for code in ("CA", "US", "GB")
    ]  # fmt: skip
    profile = candidate.application_profile.model_copy(update={"work_authorizations": entries})
    return candidate.model_copy(update={"application_profile": profile})


@pytest.mark.parametrize(("label", "kind"), _CASES)
def test_only_known_question_forms_are_answered_by_code(label: str, kind: str | None) -> None:
    assert legal_question(label) == kind
    for sponsorship in (False, True):
        candidate = _candidate(sponsorship)
        field = FormField(id="f", label=label, kind="select", options=("Yes", "No"), required=True)
        posting = PostingContext(employer="X", title="Dev", country="CA", source="Greenhouse", summary="")
        found = resolve_field(field, profile_facts(candidate), posting)
        given = expected(candidate, field) or (None if found is None else found.value)
        yes = {AUTH: True, SPONSOR: sponsorship, WITHOUT: not sponsorship}.get(kind or "")
        if kind is OWNER:
            assert given is None
        elif given is not None:  # a question naming no country is answered for the posting's country
            assert given == ("Yes" if yes else "No")
        else:
            pytest.fail(f"no answer for a known form: {label}")


def test_a_current_only_sponsorship_question_is_the_owners_when_sponsorship_is_needed_later() -> None:
    field = FormField(id="f", label="Do you currently require sponsorship to work in Canada?", kind="select",
                      options=("Yes", "No"), required=True)  # fmt: skip
    assert expected(_candidate(False), field) == "No" and expected(_candidate(True), field) is None
