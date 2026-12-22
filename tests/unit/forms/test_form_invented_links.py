"""The form never types a link, handle or address the candidate did not give (live Greenhouse "@example", F-P3-8)."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.forms.application.toolbox import FormToolbox
from job_automation.forms.domain.fill import invented_contact
from job_automation.forms.ports import FormToolLoopOutcome, FormToolLoopRequest, FormToolToolboxPort
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_candidate, make_pair, sample_forms_candidate

_OWN_LINK = "https://linkedin.example.invalid/in/mina"  # the synthetic candidate's only link
_INVENTED = {"tw": "@example", "pf": "https://example.com/portfolio", "ol": "https://example.com/other"}
_OPTIONAL_LINKS = (
    _field("tw", "Twitter", req=False),
    _field("pf", "Portfolio", req=False),
    _field("ol", "Other Links", req=False),
)


class _FillingLoop:
    """A scripted tool loop that types what the live model typed, then reports completion."""

    def __init__(self, fill: dict[str, str]) -> None:
        self.fill = fill
        self.result: dict[str, object] = {}

    async def run(self, request: FormToolLoopRequest, toolbox: FormToolToolboxPort) -> FormToolLoopOutcome:
        self.result = await toolbox.fill_form_fields(self.fill)
        return FormToolLoopOutcome(status="completed", llm_calls_used=1)


@_sync
async def test_the_tool_loop_never_fills_optional_link_fields_with_invented_values(tmp_path: Path) -> None:
    loop = _FillingLoop({**_INVENTED, "why": "I enjoy building reliable services."})
    rig = _Rig(tmp_path)
    rig.service.tool_loop = loop
    page = HtmlPage([_form(*_KNOWN, _field("why", "Why this team?"), *_OPTIONAL_LINKS, final=True)])
    await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="resume.pdf")
    for field_id in _INVENTED:
        assert not page.values.get(field_id), field_id
    assert page.values.get("why") == "I enjoy building reliable services."


@_sync
async def test_the_toolbox_refuses_invented_contacts_and_keeps_the_candidates_own() -> None:
    candidate = build_candidate(sample_forms_candidate())
    page = HtmlPage(
        [
            _form(
                _field("web", "Personal website"),
                _field("prof", "Share a link to something you built"),
                _field("why", "Why this team?"),
                *_OPTIONAL_LINKS,
                final=True,
            )
        ]
    )
    toolbox = FormToolbox(site="greenhouse", page=page, candidate=candidate)
    fields = (await toolbox.inspect_page())["fields"]
    assert isinstance(fields, list)
    editable = {f["id"]: f["editable"] for f in fields}
    assert not any(editable[i] for i in _INVENTED)

    result = await toolbox.fill_form_fields(
        {**_INVENTED, "web": "https://example.com/me", "prof": _OWN_LINK, "why": "See https://example.com/me"}
    )
    refused = result["refused"]
    assert isinstance(refused, dict)
    assert set(refused) == {*_INVENTED, "web", "why"}
    assert result["filled"] == ["prof"]
    assert page.values == {"prof": _OWN_LINK}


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
    assert invented_contact(text, build_candidate(sample_forms_candidate()))


@pytest.mark.parametrize(
    "text",
    [_OWN_LINK, "linkedin.example.invalid/in/mina/", "@mina", "mina@example.test", "I build reliable services."],
)
def test_the_candidates_own_link_handle_and_email_are_not_invented(text: str) -> None:
    assert not invented_contact(text, build_candidate(sample_forms_candidate()))


@_sync
async def test_the_first_pass_never_types_an_invented_link_into_a_required_field(tmp_path: Path) -> None:
    rig = _Rig(tmp_path, answers={"web": "https://example.com/portfolio", "why": "I enjoy reliable services."})
    page = HtmlPage([_form(*_KNOWN, _field("web", "Personal website"), _field("why", "Why this team?"), final=True)])
    route = await rig.service.fill_page(rig.job, page)
    assert not page.values.get("web")
    assert page.values.get("why") == "I enjoy reliable services."
    assert "MISSING:Personal website" in route.reasons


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
    assert not invented_contact(text, build_candidate(sample_forms_candidate()))
