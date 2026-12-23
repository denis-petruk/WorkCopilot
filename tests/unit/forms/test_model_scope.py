"""What a model may decide on a form: never identifiers, the law, consent, private history or invented contacts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.candidate.domain.models import Location
from job_automation.forms.domain.fill import (
    hard_pii_category,
    invented_contact,
    may_ask,
    may_send,
    still_empty,
)
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import PostingContext, confirmed_answer
from job_automation.forms.ports import OpenResponseRequest
from job_automation.shared.llm import LLMUnavailable
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_candidate, make_pair, sample_forms_candidate

OWNER_ONLY = (
    "Are you a U.S. Person as defined by ITAR?",
    "Do you hold a green card?",
    "Are you a protected person or convention refugee in Canada?",
    "Are you on OPT or CPT?",
    "Are you of legal working age?",
    "Do you identify as an Indigenous person?",
    "Êtes-vous légalement autorisé à travailler au Canada ?",
    "Avez-vous besoin d'un parrainage pour travailler au Canada ?",
    "¿Está autorizado para trabajar en España?",
    "Describe su estatus migratorio",
    "Describe your immigration status",
    "Tell us about your right to work in this country",
    "Why would you need a work permit?",
    "Tell us about any health condition we should know of",
    "Why us? Are you at least 18?",
    "Please describe whether you are a citizen",
    # clearance
    "Describe any experience you have with security clearances you currently hold",
    "Tell us about your experience with classified work and whether you are security cleared",
    # dismissal and reasons for leaving
    "Why were you let go from a previous role?",
    "Why are you leaving your current company?",
    "Tell us why you were laid off from your last job",
    "Why are you looking for a new role?",



    # military service
    "Describe your experience in the armed forces",
    "Tell us about your time serving in the navy or army reserves",
    # leave and gaps
    "Share your experience with maternity or parental leave",
    "Explain the gap on your resume and your career break",
    "Tell us about your time off work as a caregiver",
    # health
    "Describe how your ADHD affects your work",
    "Tell us about an injury or illness that affected your role",
    # nationality and origin
    "What is your motivation for leaving your home country?",
    "Tell us where you grew up and your first language",
    "Why did you move to this country from abroad?",
    # the same topics in the words of a chatty form
    "Are you subject to a non-compete agreement?",
    "Which permit do you hold?",
    "Are you free to work for any employer?",
    "Have you ever been charged with a crime?",
    "Have you ever been fired?",
    "Do you need any accommodations during the interview process?",
    "Are you able to lift 50 pounds?",
    "Do you have children?",
    "Do you identify as a visible minority?",
    "How do you identify?",
    "Are you 18 or older?",
    "What year were you born?",
    "What are your political views?",
    "What is your current compensation?",
    "Does $90,000 work for you?",
    "Is the information in this application true and complete?",
    "Type your initials",
    "Did you use AI to write this application?",
    "May we contact your current employer?",
    "Have you previously worked here?",
    "Are you a current or former Example employee?",
)
FACTS = (  # the model may settle these from the résumé; the last is in no language code can read
    "How many years of Python experience do you have?",
    "What is your current job title?",
    "Do you have experience with Kubernetes?",
    "When can you start?",
    "Anything else?",
    "Describe a project you are proud of.",
    "Do you have any relatives working here?",
    "Do you have a conflict of interest?",
    "Pourquoi voulez-vous travailler ici ?",
)


LOGISTICS = (  # the model may answer these; the owner sees each answer before Submit
    "Can you work in the office three days a week?",
    "Are you willing to relocate?",
    "Are you open to a contract role?",
    "Do you have experience with text generation?",
    "How do you identify performance problems?",
)


_NAMES = ("Preferred Name", "Name Pronunciation", "Preferred Name Pronunciation", "Nickname", "Your name",
          "Candidate name", "Applicant's name")  # fmt: skip


def _text(label: str, kind: Any = "textarea", options: tuple[str, ...] = ()) -> FormField:
    return FormField(id="q", label=label, kind=kind, options=options, required=True)


def _candidate() -> Any:
    return build_candidate(sample_forms_candidate())


@pytest.mark.parametrize("label", LOGISTICS + FACTS[:-1])
def test_simple_facts_and_logistics_stay_with_the_model(label: str) -> None:
    assert may_ask(_text(label, "select", ("Yes", "No")))


@pytest.mark.parametrize("label", OWNER_ONLY)
def test_no_list_of_options_opens_an_owner_question(label: str) -> None:
    assert not may_ask(_text(label, "select", ("Yes", "No")))


@pytest.mark.parametrize("label", _NAMES)
def test_a_name_field_is_never_the_models(label: str) -> None:
    assert not may_send(label)


def test_a_preferred_name_is_the_confirmed_first_name_but_its_pronunciation_is_not() -> None:
    candidate, posting = _candidate(), PostingContext("Example Corp", "CA")
    for label in ("Preferred Name", "Preferred name*", "Preferred First Name"):
        assert confirmed_answer(_text(label, "text"), candidate, posting) == candidate.personal_info.first_name
    assert confirmed_answer(_text("Preferred Name Pronunciation", "text"), candidate, posting) is None


_OWN_LINK = "https://linkedin.example.invalid/in/mina"  # the synthetic candidate's only link


@pytest.mark.parametrize(
    "text",
    [
        "@example",
        "https://example.com/portfolio",
        "www.example.com",
        "write to someone@example.com",
        "x @handle y",
        "example.com/portfolio",
        "github.com/someone",
        "see example.com.",
        "example.net",
        "mysite.io",
        "janedoe.xyz",
        "example.tech",
    ],
)
def test_an_unknown_link_handle_or_email_is_invented(text: str) -> None:
    assert invented_contact(text, _candidate())


@pytest.mark.parametrize(
    "text",
    [_OWN_LINK, "linkedin.example.invalid/in/mina/", "@mina", "mina@example.test", "I build reliable services."],
)
def test_the_candidates_own_link_handle_and_email_are_not_invented(text: str) -> None:
    assert not invented_contact(text, _candidate())


@pytest.mark.parametrize(
    "text",
    [
        "I use Node.js and Next.js/React.",
        "C#/.NET and ASP.NET Core",
        "Python 3.13, e.g. typed code",
        "U.S. teams",
        "Python 3.13/3.12",
        "version 2.0/3.0 APIs",
    ],
)
def test_technology_names_in_prose_are_not_links(text: str) -> None:
    assert not invented_contact(text, _candidate())


_WHY = '<label for="why">Why us?</label><textarea id="why" required></textarea>'


@_sync
async def test_only_a_required_open_question_is_drafted_and_nothing_private_is_sent(tmp_path: Path) -> None:
    rig = _Rig(tmp_path, answers={"why": "I enjoy backend work."})
    page = HtmlPage([_form(
        *_KNOWN, _field("f_dob", "Date of birth"), _field("f_ssn", "SSN"), _WHY,
        _field("fun", "Why this team?", req=False), final=True,
    )])  # fmt: skip
    left = await rig.fill(page, (
        "# Mina Example\nmina@example.test\n## Summary\nBackend engineer.\nDate of birth: 1990-01-01"
    ))

    assert left == ("SSN",) and page.values["why"] == "I enjoy backend work." and "fun" not in page.values
    [request] = rig.writer.requests
    assert [q.id for q in request.questions] == ["why"] and "Backend engineer." in rig.writer.seen()
    for private in ("f_dob", "SSN", "1990-01-01", "1990-02-03", "mina@example.test", "555-0100"):
        assert private not in rig.writer.seen()


@pytest.mark.parametrize("draft", [
    "", "See https://example.com/me", "Follow me @example", "I am [NAME] and I like it.", "x" * 2001,
])  # fmt: skip
@_sync
async def test_a_draft_that_may_not_be_typed_leaves_the_question_to_the_owner(tmp_path: Path, draft: str) -> None:
    page = HtmlPage([_form(_WHY, final=True)])
    assert await _Rig(tmp_path, answers={"why": draft}).fill(page) == ("Why us?",) and page.values == {}


@_sync
async def test_a_writer_that_is_not_available_leaves_the_question_to_the_owner(tmp_path: Path) -> None:
    class Down:
        def draft(self, request: OpenResponseRequest) -> dict[str, str]:
            raise LLMUnavailable("down")

    rig = _Rig(tmp_path)
    rig.service.open_writer = Down()
    assert await rig.fill(HtmlPage([_form(_WHY, final=True)])) == ("Why us?",)


@_sync
async def test_a_resume_written_before_the_last_check_is_never_sent(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    pair = make_pair("job-0")  # no stamp of the résumé the owner checked
    page = HtmlPage([_form(_WHY, final=True)])
    left = await rig.service.fill(page, rig.job, pair, rig.candidate, resume="resume.pdf", letter="letter.pdf")
    assert left == ("Why us?",) and rig.writer.requests == []


@_sync
async def test_a_page_of_owner_questions_reaches_no_model(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    page = HtmlPage([_form(*(_field(f"q{n}", label) for n, label in enumerate(OWNER_ONLY)), final=True)])
    assert await rig.fill(page) == OWNER_ONLY and rig.writer.requests == [] and page.values == {}


@pytest.mark.parametrize("country", ["US", "DE"])
@_sync
async def test_a_legal_answer_stays_in_its_country(tmp_path: Path, country: str) -> None:
    rig = _Rig(tmp_path)  # confirmed for Canada only
    rig.posted_in(country)
    page = HtmlPage([_form(_select("q", "Are you legally authorized to work?", ("Yes", "No"), blank=""), final=True)])
    assert await rig.fill(page) == ("Are you legally authorized to work?",) and page.values == {}


@pytest.mark.parametrize("question", [
    "Do you have unrestricted work rights in the location of this role?", "Country of origin",
    "Do you confirm that all statements in this application are true?",
])  # fmt: skip
@_sync
async def test_what_only_the_owner_may_say_is_never_sent(tmp_path: Path, question: str) -> None:
    rig = _Rig(tmp_path)
    page = HtmlPage([_form(_select("q", question, ("Yes", "No"), blank=""), final=True)])
    assert await rig.fill(page) == (question,) and page.values == {} and rig.writer.requests == []


_HARD_PII = [
    ("SSN", "hard_pii"),
    ("SIN", "hard_pii"),
    ("Social Insurance Number", "hard_pii"),
    ("Government ID", "hard_pii"),
    ("Gov ID", "hard_pii"),
    ("Passport number", "hard_pii"),
    ("Security clearance", "hard_pii"),
    ("Date of birth", "hard_pii"),
    ("DOB", "hard_pii"),
    ("First name", None),
    ("Why us?", None),
    ("Since when are you available?", None),
]


@pytest.mark.parametrize(("label", "category"), _HARD_PII)
def test_hard_pii_labels(label: str, category: str | None) -> None:
    assert hard_pii_category(label) == category



@pytest.mark.parametrize(("extra", "hard"), [((), False), ((_WHY,), True)])
@_sync
async def test_the_empty_fields_go_out_in_one_request_to_the_model_they_need(
    tmp_path: Path, extra: tuple[str, ...], hard: bool
) -> None:
    rig, told = _Rig(tmp_path, answers={"place": "Yes", "team": "Neither of these"}), list[tuple[str, str]]()
    page = HtmlPage([_form(
        *_KNOWN, _select("place", "Can you work from our Toronto office twice a week?", ("Yes", "No"), blank=""),
        _select("team", "Which team would you like to join?", ("Search", "Ads"), blank=""), *extra, final=True,
    )])  # fmt: skip
    pair = make_pair(rig.job.job_id)
    pair = pair.model_copy(update={
        "resume": pair.resume.model_copy(update={"text": "Engineer.", "basis": rig.candidate.review_stamp})
    })  # fmt: skip
    left = await rig.service.fill(
        page, rig.job, pair, rig.candidate, resume="resume.pdf", letter="letter.pdf",
        tell=lambda asked, given: told.append((asked, given)),
    )
    assert left == ("Which team would you like to join?",)  # not one of its options: never typed
    (request,) = rig.writer.requests
    assert request.hard is hard and len(request.questions) == 2 + len(extra)
    assert page.values["place"] == "Yes" and ("Can you work from our Toronto office twice a week?", "Yes") in told


@pytest.mark.parametrize(("label", "home"), [
    ("What is your preferred office location?", "Toronto, ON, CA"),
    ("What time zone do you most commonly work in?", "Toronto, ON, CA"),
    ("Which team would you like to join?", ""),
])  # fmt: skip
@_sync
async def test_the_model_learns_the_home_city_only_for_a_question_about_a_place(
    tmp_path: Path, label: str, home: str
) -> None:
    offices = ("Menlo Park, CA", "Toronto, Canada")
    rig = _Rig(tmp_path, answers={"o": "Toronto, Canada"})
    info = rig.candidate.personal_info.model_copy(update={
        "location": Location(city="Toronto", region="ON", country="CA"),
    })  # fmt: skip
    rig.candidate = rig.candidate.model_copy(update={"personal_info": info})
    page = HtmlPage([_form(*_KNOWN, _select("o", label, offices, blank=""), final=True)])
    assert await rig.fill(page) == () and page.values["o"] == "Toronto, Canada"
    (request,) = rig.writer.requests
    assert request.home == home and not request.hard  # a choice from a list is the fast model's


@pytest.mark.parametrize("label", ["Address Line 1", "Mailing address", "Personal website", "LinkedIn Profile"])
def test_an_address_and_a_link_never_reach_the_model(label: str) -> None:
    assert not may_ask(_text(label, "text"))


def test_an_attestation_box_and_a_lone_box_are_nobodys_but_the_owners() -> None:
    def box(label: str, group: str = "q[]") -> FormField:
        return FormField(id="b", label=label, kind="checkbox", group=group, value="false", required=True)

    for label in ("Arbitration Agreement — Acknowledge/Confirm", "Applicant statement — I certify that this is true",
                  "Applicant Privacy Policy * — Acknowledge/Confirm"):  # fmt: skip
        assert not may_ask(box(label))
    assert may_ask(box("Which days suit you? — Monday"))
    assert not may_ask(box("Send me news", group=""))


def test_the_nameless_input_behind_a_list_is_nobodys_question() -> None:
    shim = FormField(id="x", label="", required=True)
    assert not may_ask(shim) and still_empty((shim,), {}) == ()
