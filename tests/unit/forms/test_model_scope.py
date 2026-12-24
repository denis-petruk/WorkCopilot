"""What a model may decide on a form: never identifiers, private history, missing facts or invented contacts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.candidate.domain.models import Location
from job_automation.forms.domain.fill import (
    invented_contact,
    is_sensitive,
    may_ask,
    may_send,
    still_empty,
)
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.rules import PostingContext
from job_automation.forms.ports import OpenResponseRequest
from job_automation.shared.llm import LLMUnavailable
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _select, _sync, _Writer, confirmed_answer
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_candidate, make_pair, sample_forms_candidate

OWNER_ONLY = (
    "Are you a U.S. Person as defined by ITAR?",
    "Do you hold a green card?",
    "Are you a protected person or convention refugee in Canada?",
    "Are you on OPT or CPT?",
    "Are you of legal working age?",
    "Do you identify as an Indigenous person?",
    "Are you authorized to work on an H-1B?",
    "Êtes-vous légalement autorisé à travailler au Canada ?",
    "Avez-vous besoin d'un parrainage pour travailler au Canada ?",
    "¿Está autorizado para trabajar en España?",
    "Describe su estatus migratorio",
    "Describe your immigration status",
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
    "Which permit do you hold?",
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
    "Type your initials",
    "Did you use AI to write this application?",
    # no fact in the profile, and a model once made an answer up
    "Start date month",
    "Have you completed an I-9 before?",
    "Do you have other job offers?",
    "Which languages do you speak fluently?",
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
    "Is the information in this application true and complete?",
    "I agree to the arbitration agreement",
    "I have read the privacy notice",
    "Have you previously worked here?",
    "Which currency (e.g. offers in CAD) do you work with?",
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
    assert not may_send(_text(label, "text"))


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

    assert left == ("Date of birth", "SSN")
    assert page.values["why"] == "I enjoy backend work." and "fun" not in page.values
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
        async def draft(self, request: OpenResponseRequest) -> dict[str, str]:
            raise LLMUnavailable("down")

    rig = _Rig(tmp_path)
    rig.service.open_writer = Down()
    assert await rig.fill(HtmlPage([_form(_WHY, final=True)])) == ("Why us?",)


@_sync
async def test_a_busy_writer_is_asked_once_more(tmp_path: Path) -> None:
    class Busy(_Writer):
        async def draft(self, request: OpenResponseRequest) -> dict[str, str]:
            answers = await super().draft(request)
            if len(self.requests) == 1:
                raise LLMUnavailable("busy")
            return answers

    rig = _Rig(tmp_path)
    rig.service.open_writer = writer = Busy({})
    assert await rig.fill(HtmlPage([_form(_WHY, final=True)])) == () and len(writer.requests) == 2


@_sync
async def test_a_page_of_owner_questions_reaches_no_model(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    page = HtmlPage([_form(*(_field(f"q{n}", label) for n, label in enumerate(OWNER_ONLY)), final=True)])
    assert await rig.fill(page) == OWNER_ONLY and rig.writer.requests == [] and page.values == {}


@pytest.mark.parametrize("country", ["US", "DE"])
@_sync
async def test_a_legal_answer_stays_in_its_country(tmp_path: Path, country: str) -> None:
    rig = _Rig(tmp_path)  # lives in Canada and confirmed it for Canada only
    rig.posted_in(country)
    page = HtmlPage([_form(_select("q", "Are you legally authorized to work?", ("Yes", "No"), blank=""), final=True)])
    assert await rig.fill(page) == () and page.values == {"q": "No"} and rig.writer.requests == []


@pytest.mark.parametrize("question", [
    "Country of origin",
    "Are you a citizen of the country this role is in?",
])  # fmt: skip
@_sync
async def test_what_only_the_owner_may_say_is_never_sent(tmp_path: Path, question: str) -> None:
    rig = _Rig(tmp_path)
    page = HtmlPage([_form(_select("q", question, ("Yes", "No"), blank=""), final=True)])
    assert await rig.fill(page) == (question,) and page.values == {} and rig.writer.requests == []


_HARD_PII = [
    "SSN",
    "SIN",
    "Social Insurance Number",
    "Government ID",
    "Gov ID",
    "Passport number",
    "Security clearance",
    "Date of birth",
    "DOB",
]


@pytest.mark.parametrize("label", _HARD_PII)
def test_a_question_for_a_hard_identifier_is_never_the_models(label: str) -> None:
    assert is_sensitive(label) and not may_send(_text(label, "text"))


@pytest.mark.parametrize("extra", [(), (_WHY,)])
@_sync
async def test_the_empty_fields_go_out_in_one_request(
    tmp_path: Path, extra: tuple[str, ...]
) -> None:
    rig, told = _Rig(tmp_path, answers={"place": "Yes", "team": "Neither of these"}), list[tuple[str, str]]()
    page = HtmlPage([_form(
        *_KNOWN, _select("place", "Can you work from our Toronto office twice a week?", ("Yes", "No"), blank=""),
        _select("team", "Which team would you like to join?", ("Search", "Ads"), blank=""), *extra, final=True,
    )])  # fmt: skip
    pair = make_pair()
    pair = pair.model_copy(update={
        "resume": pair.resume.model_copy(update={"text": "Engineer."})
    })  # fmt: skip
    left = await rig.service.fill(
        page, rig.job, pair, rig.candidate, resume="resume.pdf", letter="letter.pdf",
        tell=lambda asked, given: told.append((asked, given)),
    )
    assert left == ("Which team would you like to join?",)  # not one of its options: never typed
    (request,) = rig.writer.requests
    assert len(request.questions) == 2 + len(extra)
    assert page.values["place"] == "Yes" and ("Can you work from our Toronto office twice a week?", "Yes") in told


@pytest.mark.parametrize(("label", "home"), [
    ("What is your preferred office location?", "Toronto, ON, CA, Eastern Time (ET, EST)"),
    ("What time zone do you most commonly work in?", "Toronto, ON, CA, Eastern Time (ET, EST)"),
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
    assert request.home == home


@pytest.mark.parametrize("label", ["Address Line 1", "Mailing address", "Personal website", "LinkedIn Profile"])
def test_an_address_and_a_link_never_reach_the_model(label: str) -> None:
    assert not may_ask(_text(label, "text"))


def _box(field_id: str, label: str) -> str:
    return _field(field_id, label, typ="checkbox")


@_sync
async def test_what_binds_the_owner_may_be_ticked_and_comes_first_in_the_list(tmp_path: Path) -> None:
    """The model agrees to terms and certifies; the owner reads those answers before all others."""
    rig = _Rig(tmp_path, answers={
        "why": "I enjoy it.", "doc": "I acknowledge it", "terms": "true", "true": "true", "news": "false",
    })  # fmt: skip
    page, told = HtmlPage([_form(
        _WHY, _box("terms", "I agree to the arbitration agreement"), _box("true", "I certify that this is true"),
        _box("news", "Send me news"), _select("doc", "Please review the linked document", ("I acknowledge it",)),
        _field("sig", "Signature: type your full name"), final=True,
    )]), list[tuple[str, str]]()  # fmt: skip
    left = await rig.service.fill(
        page, rig.job, make_pair(), rig.candidate, resume="resume.pdf", letter="letter.pdf",
        tell=lambda asked, given: told.append((asked, given)),
    )
    info = rig.candidate.personal_info
    name = f"{info.first_name} {info.last_name}"
    assert left == ("Send me news",) and page.values["terms"] == page.values["true"] == "true"
    assert page.values["sig"] == name and sorted(told[:4]) == [
        ("I agree to the arbitration agreement", "ticked"), ("I certify that this is true", "ticked"),
        ("Please review the linked document", "I acknowledge it"), ("Signature: type your full name", name),
    ]  # fmt: skip
    assert told[4:] == [("Why us?", "I enjoy it.")]


def test_a_box_to_tick_with_no_words_is_never_asked() -> None:
    """What the owner could not read in the list stays empty."""
    assert not may_ask(_text("", "checkbox")) and not may_ask(_text(" * ", "checkbox"))


@pytest.mark.parametrize(("said", "ticked"), [
    ("Python\nGo", {"b1", "b2"}), ("- Python", {"b1"}), ("Cobol", set()), ("Yes, I do\nNo, none", set()),
])  # fmt: skip
@_sync
async def test_every_box_that_applies_is_ticked(tmp_path: Path, said: str, ticked: set[str]) -> None:
    class Boxes(HtmlPage):
        async def snapshot(self) -> Any:
            seen = await super().snapshot()
            return seen.model_copy(update={"fields": tuple(
                f.model_copy(update={"group": "q[]", "label": f"Which apply? — {f.label}", "value": f.value or "false"})
                for f in seen.fields
            )})  # fmt: skip

    page = Boxes([_form(*(_box(f"b{n}", text) for n, text in enumerate(("Yes, I do", "Python", "Go", "No, none"))),
                        final=True)])  # fmt: skip
    left = await _Rig(tmp_path, answers={"q[]": said}).fill(page)
    assert set(page.values) == ticked and left == (() if ticked else ("Which apply?",))


def test_the_nameless_input_behind_a_list_is_nobodys_question() -> None:
    shim = FormField(id="x", label="", required=True)
    assert not may_ask(shim) and still_empty((shim,), {}) == ()


@pytest.mark.parametrize(("label", "options"), [
    ("I understand that Example Corp may use AI tools to assist in the application process.", ("Yes",)),
    ("With your permission, we may use AI software to write down your interview for your application.", ("Yes", "No")),
    ("I agree to get messages from Example Health on my phone.", ("Yes", "No")),
])  # fmt: skip
def test_a_statement_about_the_company_is_not_a_question_about_the_applicant(
    label: str, options: tuple[str, ...]
) -> None:
    assert may_ask(_text(label, "select", options), "Example Health")


def test_a_question_about_health_is_still_the_owners_at_a_company_with_health_in_its_name() -> None:
    label = "Does your health allow you to work at Example Health?"
    assert not may_ask(_text(label, "select", ("Yes", "No")), "Example Health")


@_sync
async def test_an_option_with_a_link_in_it_can_be_ticked_and_a_written_link_cannot(tmp_path: Path) -> None:
    terms = "I agree to the terms (https://example.com/privacy)"
    rig = _Rig(tmp_path, answers={"p": terms, "why": "See https://example.com/privacy"})
    page = HtmlPage([_form(*_KNOWN, _select("p", "Privacy Policy", (terms,), blank=""), _WHY, final=True)])
    assert await rig.fill(page) == ("Why us?",) and page.values["p"] == terms


@_sync
async def test_a_yes_or_no_question_about_pay_takes_yes(tmp_path: Path) -> None:
    label = "Are your salary expectations within the posted band?"
    rig = _Rig(tmp_path, answers={"s": "Yes"})
    page = HtmlPage([_form(*_KNOWN, _field("s", label), final=True)])
    assert await rig.fill(page) == () and page.values["s"] == "Yes"


def test_being_the_first_of_a_family_to_study_is_never_guessed() -> None:
    label, options = "I identify as a first-generation professional (please select one):", ("Yes", "No")
    assert not may_ask(_text(label, "select", (*options, "I don't wish to answer")))
