"""Profile answer resolver: deterministic, fail-closed legal answers (S34-03, S34-04)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from job_automation.candidate.domain.models import (
    ApplicationProfile,
    Candidate,
    Employment,
    Location,
    PersonalInfo,
    Position,
    WorkAuthorization,
)
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import (
    PostingContext,
    ProfileFacts,
    asked_country,
    classify_question,
    option_polarity,
    profile_facts,
    resolve_field,
)

_YN = ("Yes", "No")
_DESC = ("I will require sponsorship now or in the future", "I will not require sponsorship")


def _auth(code: str, sponsorship: bool | None) -> WorkAuthorization:
    return WorkAuthorization(
        country_code=code,
        authorized=True,
        requires_sponsorship=sponsorship,
        confirmed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _facts(auths: list[WorkAuthorization] | None = None, present: bool = True, **extra: object) -> ProfileFacts:
    profile = ApplicationProfile(work_authorizations=auths or [], pronouns=extra.pop("pronouns", None))  # type: ignore[arg-type]
    candidate = Candidate(
        candidate_id="c1",
        personal_info=PersonalInfo(
            first_name="Dana", location=Location(city="Toronto", region="Ontario", country="Canada")
        ),
        application_profile=profile,
        employment=[
            Employment(
                employment_id="e1", company="Affirm, Inc.", positions=[Position(position_id="p1", title="Engineer")]
            )
        ],
    )
    facts = profile_facts(candidate)
    return facts if present else replace(facts, profile_present=False)


def _posting(**kw: str | None) -> PostingContext:
    base: dict[str, str | None] = {"employer": "Acme", "title": "Dev", "country": "US", "source": None, "summary": ""}
    base.update(kw)
    return PostingContext(**base)  # type: ignore[arg-type]


def _select(label: str, options: tuple[str, ...]) -> FormField:
    return FormField(id="f1", label=label, kind="select", options=options)


def test_sponsorship_without_entry_selects_requires_option() -> None:
    facts = _facts([_auth("CA", False)])
    for options, expected in ((_YN, "Yes"), (_DESC, _DESC[0])):
        res = resolve_field(_select("Will you require sponsorship to work in the US?", options), facts, _posting())
        assert res is not None and res.value == expected and res.qclass == "sponsorship"
    work = resolve_field(_select("Are you legally authorized to work in the US?", _YN), facts, _posting())
    assert work is not None and work.value == "No"


def test_sponsorship_never_negative_without_entry() -> None:
    for facts in (_facts([]), _facts([_auth("US", True)]), _facts([_auth("CA", None)])):
        res = resolve_field(_select("Do you require visa sponsorship in the US?", _YN), facts, _posting())
        assert res is not None and res.value == "Yes"
    ok = resolve_field(_select("Do you require sponsorship?", _YN), _facts([_auth("US", False)]), _posting())
    assert ok is not None and ok.value == "No"


def test_ambiguous_polarity_fails_closed() -> None:
    field = _select("Do you require sponsorship?", ("Option A", "Option B"))
    res = resolve_field(field, _facts([]), _posting())
    assert res is not None and res.value is None and res.reason == "sponsorship_option_ambiguous"
    two_yes = _select("Do you require sponsorship?", ("Yes", "Yes, later", "No"))
    res = resolve_field(two_yes, _facts([]), _posting())
    assert res is not None and res.value is None and res.reason == "sponsorship_option_ambiguous"
    missing = resolve_field(_select("Do you require sponsorship?", _YN), _facts(present=False), _posting())
    assert missing is not None and missing.value is None and missing.reason == "profile_missing"
    unknown = resolve_field(_select("Do you require sponsorship?", _YN), _facts([]), _posting(country=None))
    assert unknown is not None and unknown.value is None and unknown.reason == "asked_country_unknown"
    assert option_polarity("Option A") is None
    assert option_polarity("I haven't been previously employed") == "negative"
    assert option_polarity("Prefer not to say") == "decline"


def test_asked_country_label_then_posting_then_none() -> None:
    assert asked_country("Authorized to work in Canada?", "US") == "CA"
    assert asked_country("Authorized to work?", "US") == "US"
    assert asked_country("Authorized to work?", "Germany") == "DE"
    assert asked_country("Authorized to work?", None) is None


def test_previous_employment_suffix_normalized_not_substring() -> None:
    label = "Have you previously been employed at Affirm?"
    yes_no = ("I have been previously employed", "I haven't been previously employed")
    res = resolve_field(_select(label, yes_no), _facts(), _posting(employer="Affirm"))
    assert res is not None and res.value == yes_no[0]
    meta = _facts()
    meta = replace(meta, employers=("Meta",))
    no = resolve_field(_select(label, yes_no), meta, _posting(employer="Metabase"))
    assert no is not None and no.value == yes_no[1]
    same = resolve_field(_select(label, yes_no), meta, _posting(employer="META Inc"))
    assert same is not None and same.value == yes_no[0]


def test_learn_source_exact_then_job_board_then_other() -> None:
    label = "How did you first learn about this job?"
    facts = _facts()
    exact = resolve_field(_select(label, ("LinkedIn", "Indeed", "Other")), facts, _posting(source="Indeed"))
    assert exact is not None and exact.value == "Indeed"
    board = resolve_field(_select(label, ("Referral", "Job board", "Other")), facts, _posting(source="Indeed"))
    assert board is not None and board.value == "Job board"
    other = resolve_field(_select(label, ("Referral", "Other")), facts, _posting(source="Indeed"))
    assert other is not None and other.value == "Other"
    text = resolve_field(FormField(id="f1", label=label), facts, _posting(source="Indeed"))
    assert text is not None and text.value == "Indeed"
    assert classify_question(label) == "learn_source"


def test_preferred_name_is_first_name() -> None:
    res = resolve_field(FormField(id="f1", label="Preferred name"), _facts(), None)
    assert res is not None and res.value == "Dana" and res.qclass == "preferred_name"


def test_pronoun_decline_maps_to_decline_option() -> None:
    options = ("He/Him", "She/Her", "Prefer not to say")
    res = resolve_field(_select("Pronouns", options), _facts(pronouns="decline"), None)
    assert res is not None and res.value == "Prefer not to say"
    got = resolve_field(_select("Pronouns", options), _facts(pronouns="she/her"), None)
    assert got is not None and got.value == "She/Her"
    unset = resolve_field(_select("Pronouns", options), _facts(), None)
    assert unset is None or unset.value is None
