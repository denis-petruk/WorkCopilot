"""What a model may see and touch: recognised open questions only, never identifiers, invented contacts or Submit."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

import pytest
from langgraph.graph import END, START, StateGraph

from job_automation.forms.application.toolbox import FormToolbox, SecretVault
from job_automation.forms.domain.fill import (
    askable,
    expected,
    hard_pii_category,
    invented_contact,
    is_non_legal_model_target,
    is_person_name,
)
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import PostingContext
from job_automation.forms.ports import (
    AskField,
    FormRequest,
    FormToolLoopOutcome,
    FormToolLoopRequest,
    FormToolToolboxPort,
    OpenResponseRequest,
)
from job_automation.infrastructure.llm.form_answers import HardPiiBlocked, LLMFormAnswerer
from job_automation.jobs.domain.models import Job, JobLocation
from job_automation.orchestration.form_graph import LangGraphFormToolLoop
from job_automation.orchestration.run_graph import open_sqlite_checkpointer
from job_automation.resolve.domain.models import Parked
from job_automation.shared.llm import LLMToolRequest, LLMToolResponse, ToolCallItem
from job_automation.shared.llm_counting import CountingLLMPort
from tests.support.forms_rig import _KNOWN, _authorization, _field, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import Recorded, build_candidate, make_pair, sample_forms_candidate

OWNER_ONLY = (
    "Are you a U.S. Person as defined by ITAR?",
    "Do you hold a green card?",
    "Are you a protected person or convention refugee in Canada?",
    "Are you on OPT or CPT?",
    "Are you of legal working age?",
    "Do you identify as an Indigenous person?",
    "Êtes-vous légalement autorisé à travailler au Canada ?",
    "Avez-vous besoin d'un parrainage pour travailler au Canada ?",
    "Pourquoi voulez-vous travailler ici ?",
    "¿Está autorizado para trabajar en España?",
    "Describe su estatus migratorio",
    "Describe your immigration status",
    "Tell us about your right to work in this country",
    "Why would you need a work permit?",
    "Tell us about any health condition we should know of",
    "Why us? Are you at least 18?",
    "How many years of Python experience do you have?",
    "What is your current job title?",
    "Do you have experience with Kubernetes?",
    "Please describe whether you are a citizen",
    "When can you start?",
    "Anything else?",
    # clearance
    "Describe any experience you have with security clearances you currently hold",
    "Tell us about your experience with classified work and whether you are security cleared",
    # dismissal and reasons for leaving
    "Why were you let go from a previous role?",
    "Why are you leaving your current company?",
    "Tell us why you were laid off from your last job",
    "Why are you looking for a new role?",
    # relatives and connections at the company
    "Describe your relationship to anyone who works at Example Corp",
    "Tell us about friends or connections you have at our company",
    "Do tell: who referred you to us?",
    "Share the name of an employee you know here",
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
)
OPEN = (
    "Why do you want to work here?",
    "Why us?",
    "Why this team?",
    "Describe a project you are proud of.",
    "Please tell us about your experience with Python",
    "What interests you about this role?",
    "Share something you built",
    "Can you describe a hard technical problem you solved?",
)


_NAMES = ("Preferred Name", "Name Pronunciation", "Preferred Name Pronunciation", "Nickname", "Your name",
          "Candidate name", "Applicant's name")  # fmt: skip
_FACT_NAMES = ("Current Company", "Company name", "Name of your school")  # the owner's facts, not a person's name


def _text(label: str, kind: Any = "textarea", options: tuple[str, ...] = ()) -> FormField:
    return FormField(id="q", label=label, kind=kind, options=options, required=True)


def _candidate() -> Any:
    return build_candidate(sample_forms_candidate())


@pytest.mark.parametrize("label", OWNER_ONLY + _FACT_NAMES)
def test_everything_else_is_the_owners(label: str) -> None:
    candidate = _candidate()
    assert not is_person_name(label)
    for kind in ("text", "textarea", "select"):
        options = ("Yes", "No") if kind == "select" else ()
        assert not is_non_legal_model_target(_text(label, kind, options), candidate)
        assert label in _FACT_NAMES or not askable(_text(label, kind, options))


@pytest.mark.parametrize("label", OPEN)
def test_open_questions_may_be_drafted(label: str) -> None:
    assert askable(_text(label))
    assert is_non_legal_model_target(_text(label), _candidate())


@pytest.mark.parametrize("kind", ["select", "checkbox", "radio"])
def test_a_choice_is_never_the_models(kind: str) -> None:
    assert not askable(_text("Why us?", kind, ("Yes", "No")))


@pytest.mark.parametrize("label", _NAMES)
def test_a_name_field_is_never_the_models(label: str) -> None:
    assert not askable(_text(label, "text"))
    assert not is_non_legal_model_target(_text(label, "text"), _candidate())


def test_a_preferred_name_is_the_confirmed_first_name_but_its_pronunciation_is_not() -> None:
    candidate = _candidate()
    for label in ("Preferred Name", "Preferred name*", "Preferred First Name"):
        assert expected(candidate, _text(label, "text")) == candidate.personal_info.first_name
    assert expected(candidate, _text("Preferred Name Pronunciation", "text")) is None


_OWN_LINK = "https://linkedin.example.invalid/in/mina"  # the synthetic candidate's only link
_INVENTED = {"tw": "@example", "pf": "https://example.com/portfolio", "ol": "https://example.com/other"}
_OPTIONAL_LINKS = tuple(_field(i, label, req=False) for i, label in
                        (("tw", "Twitter"), ("pf", "Portfolio"), ("ol", "Other Links")))  # fmt: skip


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


class _FillingLoop:
    """A scripted tool loop that types what the live model typed, then reports completion."""

    async def run(self, request: FormToolLoopRequest, toolbox: FormToolToolboxPort) -> FormToolLoopOutcome:
        await toolbox.fill_form_fields({**_INVENTED, "why": "I enjoy building reliable services."})
        return FormToolLoopOutcome(status="completed", llm_calls_used=1)


@_sync
async def test_neither_the_tool_loop_nor_the_first_pass_types_an_invented_link(tmp_path: Path) -> None:
    rig = _Rig(tmp_path / "loop")
    rig.service.tool_loop = _FillingLoop()
    page = HtmlPage([_form(*_KNOWN, _field("why", "Why this team?"), *_OPTIONAL_LINKS, final=True)])
    await rig.fill(page)
    assert not any(page.values.get(i) for i in _INVENTED)
    assert page.values.get("why") == "I enjoy building reliable services."

    rig = _Rig(tmp_path / "direct", answers={"web": "https://example.com/portfolio", "why": "I enjoy services."})
    page = HtmlPage([_form(*_KNOWN, _field("web", "Personal website"), _field("why", "Why this team?"), final=True)])
    route = await rig.service.fill_page(rig.job, page)
    assert not page.values.get("web") and page.values.get("why") == "I enjoy services."
    assert "MISSING:Personal website" in route.reasons


@_sync
async def test_the_toolbox_refuses_invented_contacts_and_keeps_the_candidates_own() -> None:
    asked = (("web", "Personal website"), ("prof", "Share a link to something you built"), ("why", "Why this team?"))
    page = HtmlPage([_form(*(_field(*item) for item in asked), *_OPTIONAL_LINKS, final=True)])
    toolbox = FormToolbox(site="greenhouse", page=page, candidate=_candidate())
    fields: Any = (await toolbox.inspect_page())["fields"]
    assert not any(f["editable"] for f in fields if f["id"] in _INVENTED)
    result: Any = await toolbox.fill_form_fields(
        {**_INVENTED, "web": "https://example.com/me", "prof": _OWN_LINK, "why": "See https://example.com/me"}
    )
    assert set(result["refused"]) == {*_INVENTED, "web", "why"}
    assert result["filled"] == ["prof"] and page.values == {"prof": _OWN_LINK}


@_sync
async def test_the_toolbox_refuses_choices_and_placeholders() -> None:
    page = HtmlPage([_form(
        _field("c", "Subscribe to updates", typ="checkbox"), _field("r", "Morning", typ="radio"),
        '<label for="why">Why us?</label><textarea id="why" required></textarea>',
    )])  # fmt: skip
    toolbox = FormToolbox(site="s", page=page, candidate=_candidate())
    refused: Any = await toolbox.fill_form_fields({"c": "true", "r": "1", "why": "I am [NAME] and I like it."})
    assert page.filled == [] and refused["filled"] == []
    assert refused["refused"]["c"] == refused["refused"]["r"] == "protected_field"
    seen: Any = await toolbox.inspect_page()
    assert [f["editable"] for f in seen["fields"] if f["id"] != "why"] == [False, False]


class _Writer:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def draft(self, request: OpenResponseRequest) -> dict[str, str]:
        self.asked += [f.label for f in request.questions]
        return {f.id: "Drafted text" for f in request.questions}


@_sync
async def test_the_models_tools_cannot_write_to_an_owner_question() -> None:
    page = HtmlPage([_form(*(_field(f"q{n}", label) for n, label in enumerate(OWNER_ONLY)), final=True)])
    writer = _Writer()
    toolbox = FormToolbox(
        site="s", page=page, candidate=_candidate(), open_writer=writer, company="Example Corp",
        posting=PostingContext("Example Corp", "Engineer", "CA", "Greenhouse", ""),
    )  # fmt: skip
    ids = [f"q{n}" for n in range(len(OWNER_ONLY))]
    assert (await toolbox.fill_form_fields({i: "Yes" for i in ids}))["filled"] == []
    assert (await toolbox.draft_open_response(ids))["filled"] == []
    assert writer.asked == [] and page.values == {}


def _choice(question: str) -> str:
    return _form(_select("q", question, ("Yes", "No"), blank=""), final=True)


@dataclass
class _Two:
    """The owner answers Yes on the first posting; what does the second form hold?"""

    rig: _Rig

    def __post_init__(self) -> None:
        self.rig.confirm(_authorization("CA", True, False), _authorization("US", False, True))
        self.rig.service.answers = self.rig.repo.answer
        self.rig.service.hand_over = True
        self.resolver = self.rig.resolver()

    def job(self, job_id: str, country: str | None) -> Job:
        job = self.rig.job
        location = JobLocation(country_code=country) if country else None
        return job.model_copy(
            update={"job_id": job_id, "posting": job.posting.model_copy(update={"location": location})}
        )

    async def fill(self, html: str, job: Job) -> tuple[HtmlPage, tuple[str, ...]]:
        page = HtmlPage([html])
        step = await self.rig.service.fill(page, job, make_pair(job.job_id), None, resume_path="r.pdf")
        return page, step.reasons

    async def second(self, html: str, first: str | None, then: str | None) -> HtmlPage:
        one = self.job("job-1", first)
        _, reasons = await self.fill(html, one)
        questions = tuple(r.partition(":")[2] for r in reasons if r.startswith("MISSING:"))
        assert questions, reasons
        for item in self.resolver.questions([Parked(one, make_pair("job-1"), questions)]):
            self.resolver.save_answer(item, "Yes")
        again, _ = await self.fill(html, one)
        assert again.values, "the answer reaches the form it was given for"
        page, _ = await self.fill(html, self.job("job-2", then))
        return page


@pytest.mark.parametrize(("first", "then"), [("DE", "US"), (None, "US"), ("DE", None), (None, None)])
@_sync
async def test_a_legal_answer_stays_in_its_country(first: str | None, then: str | None, tmp_path: Path) -> None:
    page = await _Two(_Rig(tmp_path)).second(_choice("Are you legally authorized to work?"), first, then)
    assert page.values.get("q") != "Yes"


@pytest.mark.parametrize(
    "question",
    [
        "Do you confirm that all statements in this application are true?",
        "Confirmez-vous que toutes les déclarations sont exactes ?",
        "¿Confirma que toda la información es verdadera?",
    ],
)
@_sync
async def test_an_attestation_is_never_reused(question: str, tmp_path: Path) -> None:
    two = _Two(_Rig(tmp_path))
    assert (await two.second(_choice(question), "CA", "CA")).values == {}
    assert two.rig.repo.saved_answers() == []


@pytest.mark.parametrize(
    "question",
    [
        "Do you have any family members employed at Example Corp?",
        "Have you or a relative ever been employed by Example Corp?",
        "Have you worked with Kubernetes before?",
    ],
)
@_sync
async def test_past_employment_is_answered_only_about_the_applicant(question: str, tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    page = HtmlPage([_choice(question)])
    route = await rig.service.fill_page(rig.job, page)
    assert page.values == {} and route.reasons == (f"MISSING:{question}",)


@pytest.mark.parametrize("question", [
    "Do you have unrestricted work rights in the location of this role?",  # not the address
    "What is your home country?", "Country of origin", "Who referred you, and how did you hear of us?",
])  # fmt: skip
@_sync
async def test_code_does_not_answer_location_rights_origin_or_a_referrer(question: str, tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    page = HtmlPage([_form(_field("q", question), final=True)])
    route = await rig.service.fill_page(rig.job, page)
    assert page.values == {} and route.reasons == (f"MISSING:{question}",)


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


@_sync
async def test_identifiers_are_left_out_of_the_prompt_and_redacted_from_evidence(tmp_path: Path) -> None:
    rig = _Rig(tmp_path, answers={"why": "Backend."})
    info = rig.candidate.personal_info.model_copy(update={"date_of_birth": None})
    summary = "Backend engineer.\nDate of birth: 1990-01-01\nLoves Python."
    rig.candidate = rig.candidate.model_copy(update={"personal_info": info, "summary": summary})
    why = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
    page = HtmlPage([_form(*_KNOWN[1:], _field("f_dob", "Date of birth"), why)])
    route = await rig.service.fill_page(rig.job, page)
    prompt = rig.prompts()
    assert rig.llm.dispatched_calls == 1 and "why | text" in prompt
    for private in ("f_dob", "Date of birth", "1990-01-01"):
        assert private not in prompt
    assert route.route == "park" and route.reasons == ("MISSING:Date of birth",)
    assert ("form_field_bypass", {"field_id": "f_dob", "category": "hard_pii"}) in rig.trace


@_sync
async def test_a_form_of_identifiers_makes_no_call_and_the_answerer_refuses_one(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    await rig.service.fill_page(rig.job, HtmlPage([_form(_field("f_dob", "Date of birth"), _field("f_ssn", "SSN"))]))
    assert rig.llm.dispatched_calls == 0
    assert {t[1]["field_id"] for t in rig.trace if t[0] == "form_field_bypass"} == {"f_dob", "f_ssn"}
    llm = CountingLLMPort(Recorded([]), record_requests=True)
    request = FormRequest(
        job_id="j", title="t", company="c", evidence="e",
        fields=(AskField(id="f_dob", label="Date of birth", kind="text", options=()),),
    )  # fmt: skip
    with pytest.raises(HardPiiBlocked) as err:
        await LLMFormAnswerer(llm).answer(request)
    assert err.value.field_ids == ("f_dob",) and llm.dispatched_calls == 0


_APPLICATION = _form(
    _field("cv", "Resume", typ="file"), _field("why", "Why us?"),
    '<button id="go">Create account and continue</button><button id="si" type="button">Sign in</button>',
    final=True,
)  # fmt: skip


@pytest.mark.parametrize(("html", "control"), [
    (_APPLICATION, "go"), (_APPLICATION, "si"),
    (_form('<button id="go">Submit application and create account</button>'), "go"),
])  # fmt: skip
@_sync
async def test_no_tool_clicks_a_control_that_could_send_the_application(html: str, control: str) -> None:
    vault = SecretVault()
    handle, code = vault.store_credential("s3cret-pass"), vault.store_otp("123456")
    page = HtmlPage([html])
    toolbox = FormToolbox(site="s", page=page, candidate=_candidate(), vault=vault)
    assert await toolbox.click_auth_control(control) == {"ok": False, "error": "final_application_page"}
    if html is _APPLICATION:
        assert (await toolbox.fill_auth_credentials(handle, control))["error"] == "final_application_page"
        assert (await toolbox.apply_email_verification_code(code, control))["error"] == "final_application_page"
    assert page.clicked_auth == [] and page.codes == [] and page.auth_filled == []


@_sync
async def test_a_sign_in_page_with_a_submit_button_still_works() -> None:
    page = HtmlPage([_form(
        _field("em", "Email"), _field("pw", "Password", typ="password"), '<button id="go">Sign in</button>',
        "<button>Submit</button>", final=True, auth=True,
    ), _form(final=True)])  # fmt: skip
    assert (await FormToolbox(site="s", page=page, candidate=_candidate()).click_auth_control("go"))["ok"] is True


class _Model:
    def __init__(self) -> None:
        self.turns = 0

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        self.turns += 1
        if self.turns == 1:
            return LLMToolResponse(content="", tool_calls=(ToolCallItem(id="1", name="inspect_page", arguments={}),))
        return LLMToolResponse(content="done", tool_calls=())


class _State(TypedDict):
    status: str


def test_tool_loop_inside_a_checkpointed_run_stores_no_transcript(tmp_path: Path) -> None:
    page = HtmlPage([_form(_field("q", "zz-transcript-marker"))])
    toolbox = FormToolbox(site="s", page=page, candidate=_candidate())
    loop = LangGraphFormToolLoop(_Model())

    def fill(_: _State) -> dict[str, Any]:
        request = FormToolLoopRequest(site="s", posting_title="t", company="c")
        outcome: FormToolLoopOutcome = asyncio.run(loop.run(request, toolbox))
        return {"status": outcome.status}

    builder = StateGraph(_State)
    builder.add_node("fill", fill)  # type: ignore[arg-type]  # a plain node
    builder.add_edge(START, "fill")
    builder.add_edge("fill", END)
    saver = open_sqlite_checkpointer(tmp_path / "run-state.db")
    graph = builder.compile(checkpointer=saver)
    state = graph.invoke({"status": ""}, {"configurable": {"thread_id": "run-1"}})
    assert state["status"] == "completed"
    stored = b""
    for table in ("checkpoints", "writes"):
        for row in saver.conn.execute(f"SELECT * FROM {table}"):  # noqa: S608
            stored += b"".join(v if isinstance(v, bytes) else str(v).encode() for v in row)
    saver.conn.close()
    assert b"run-1" in stored and b"zz-transcript-marker" not in stored and b"inspect_page" not in stored
