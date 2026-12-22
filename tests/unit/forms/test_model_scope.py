"""A model drafts only recognised open questions; a saved answer goes no further than it was given."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from job_automation.candidate.domain.models import ApplicationProfile, WorkAuthorization
from job_automation.forms.application.toolbox import FormToolbox
from job_automation.forms.domain.fill import askable, is_non_legal_model_target
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import PostingContext
from job_automation.forms.ports import OpenResponseRequest
from job_automation.jobs.domain.models import Job, JobLocation
from job_automation.resolve.application.service import ResolveService
from job_automation.resolve.domain.models import Parked
from tests.support.forms_rig import _field, _form, _Rig, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import make_pair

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


def _text(label: str, kind: Any = "textarea", options: tuple[str, ...] = ()) -> FormField:
    return FormField(id="q", label=label, kind=kind, options=options, required=True)


@pytest.mark.parametrize("label", OWNER_ONLY)
def test_everything_else_is_the_owners(label: str, tmp_path: Path) -> None:
    candidate = _Rig(tmp_path).candidate
    for kind in ("text", "textarea", "select"):
        options = ("Yes", "No") if kind == "select" else ()
        assert not askable(_text(label, kind, options))
        assert not is_non_legal_model_target(_text(label, kind, options), candidate)


@pytest.mark.parametrize("label", OPEN)
def test_open_questions_may_be_drafted(label: str, tmp_path: Path) -> None:
    assert askable(_text(label))
    assert is_non_legal_model_target(_text(label), _Rig(tmp_path).candidate)


@pytest.mark.parametrize("kind", ["select", "checkbox", "radio"])
def test_a_choice_is_never_the_models(kind: str) -> None:
    assert not askable(_text("Why us?", kind, ("Yes", "No")))


class _Writer:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def draft(self, request: OpenResponseRequest) -> dict[str, str]:
        self.asked += [f.label for f in request.questions]
        return {f.id: "Drafted text" for f in request.questions}


@_sync
async def test_the_models_tools_cannot_write_to_an_owner_question(tmp_path: Path) -> None:
    page = HtmlPage([_form(*(_field(f"q{n}", label) for n, label in enumerate(OWNER_ONLY)), final=True)])
    writer = _Writer()
    toolbox = FormToolbox(
        site="s", page=page, candidate=_Rig(tmp_path).candidate, open_writer=writer, company="Example Corp",
        posting=PostingContext("Example Corp", "Engineer", "CA", "Greenhouse", ""),
    )  # fmt: skip
    ids = [f"q{n}" for n in range(len(OWNER_ONLY))]
    assert (await toolbox.fill_form_fields({i: "Yes" for i in ids}))["filled"] == []
    assert (await toolbox.draft_open_response(ids))["filled"] == []
    assert writer.asked == [] and page.values == {}


def _entry(code: str, authorized: bool) -> WorkAuthorization:
    return WorkAuthorization(
        country_code=code, authorized=authorized, requires_sponsorship=not authorized, confirmed_at=datetime.now(UTC)
    )


def _choice(question: str) -> str:
    options = "<option></option><option>Yes</option><option>No</option>"
    return _form(f'<label for="q">{question}</label><select id="q" required>{options}</select>', final=True)


@dataclass
class _Two:
    """The owner answers Yes on the first posting; what does the second form hold?"""

    rig: _Rig

    def __post_init__(self) -> None:
        profile = ApplicationProfile(work_authorizations=[_entry("CA", True), _entry("US", False)])
        self.rig.candidate = self.rig.candidate.model_copy(update={"application_profile": profile})
        self.rig.service.answers = self.rig.repo.answer
        self.rig.service.hand_over = True
        self.resolver = ResolveService(
            forms=self.rig.service, repository=self.rig.repo, candidate=lambda: self.rig.candidate,
            save_profile=lambda p: None, port=None, outcomes=None,  # type: ignore[arg-type]  # unused here
        )  # fmt: skip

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
    html = _form(
        f'<label for="q">{question}</label><select id="q" required><option></option><option>Yes</option>'
        "<option>No</option></select>",
        final=True,
    )
    page = HtmlPage([html])
    route = await rig.service.fill_page(rig.job, page)
    assert page.values == {} and route.reasons == (f"MISSING:{question}",)


@_sync
async def test_the_list_says_later_pages_were_not_checked(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.service.hand_over = True
    page = HtmlPage([_form(_field("city", "Location (City)")), _form(_field("p", "Phone"), final=True)])
    page.fill_error = "option_not_found"
    step = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="r.pdf")
    assert any("Later pages were not checked" in name and "legal" in name for name in step.manual), step.manual


@_sync
async def test_the_list_names_an_unticked_box_and_a_file_the_app_lacks(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.service.hand_over = True
    profile = ApplicationProfile(work_authorizations=[_entry("CA", False)])
    rig.candidate = rig.candidate.model_copy(update={"application_profile": profile})
    box = "Are you authorized to work in Canada without sponsorship?"
    html = _form(_field("c", box, typ="checkbox"), _field("t", "Transcript", typ="file"), final=True)
    step = await rig.service.fill(HtmlPage([html]), rig.job, make_pair("job-0"), None, resume_path="r.pdf")
    assert step.status == "review" and set(step.manual) == {box, "Transcript"}, (step.reasons, step.manual)


@_sync
async def test_a_question_that_mentions_a_location_is_not_given_the_address(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    page = HtmlPage([_form(_field("q", "Do you have unrestricted work rights in the location of this role?"))])
    await rig.service.fill_page(rig.job, page)
    assert page.values == {}


@pytest.mark.parametrize(
    "question", ["What is your home country?", "Country of origin", "Who referred you, and how did you hear of us?"]
)
@_sync
async def test_code_does_not_answer_origin_or_a_referrer(question: str, tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    page = HtmlPage([_form(_field("q", question), final=True)])
    route = await rig.service.fill_page(rig.job, page)
    assert page.values == {} and route.reasons == (f"MISSING:{question}",)
