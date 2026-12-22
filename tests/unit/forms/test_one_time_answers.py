"""An attestation or consent is given for one posting: it is never written down and never used again."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.forms.domain.fill import is_one_time
from job_automation.resolve.application.service import ResolveService
from job_automation.resolve.domain.models import Parked
from tests.support.forms_rig import _form, _Rig, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import make_pair

_ATTEST = "I certify this is true."
_ASKED = f"{_ATTEST} — choose one: yes / no"


def _page() -> HtmlPage:
    box = f'<label for="c">{_ATTEST}</label><input id="c" type="checkbox" required>'
    return HtmlPage([_form(box, final=True)])


@pytest.mark.parametrize("label", [
    _ASKED, "I have read the privacy notice", "Do you consent to us storing your data?",
    "By submitting this application you accept our terms", "Privacy Policy — choose one: yes / no",
    "Electronic signature",
])  # fmt: skip
def test_attestations_and_consent_are_recognised(label: str) -> None:
    assert is_one_time(label)


@pytest.mark.parametrize("label", ["What are your salary expectations?", "How did you hear about us?"])
def test_ordinary_questions_are_not(label: str) -> None:
    assert not is_one_time(label)


@_sync
async def test_a_yes_to_an_attestation_reaches_its_own_posting_only(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.service.answers = rig.repo.answer  # wired this way by `bootstrap`
    other = rig.job.model_copy(update={"job_id": "job-1"})  # the same employer
    await rig.service.apply(rig.job, make_pair("job-0"), _page(), "/tmp/resume.pdf")
    rig.repo.save_answer(rig.job.posting.company, _ASKED, "yes")

    first, second = _page(), _page()
    await rig.service.apply(rig.job, make_pair("job-0"), first, "/tmp/resume.pdf")
    result = await rig.service.apply(other, make_pair("job-1"), second, "/tmp/resume.pdf")

    assert first.values["c"] == "true" and "c" not in second.values
    assert f"MISSING:{_ASKED}" in result.reasons
    stored = "".join(p.read_text() for p in (tmp_path / "data").rglob("*.json") if "answers" in p.parts)
    assert "certify" not in stored


def test_an_attestation_saved_by_an_earlier_version_is_not_used(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    path = rig.repo._file("answers", "0" * 32)
    path.write_text('{"i certify this is true.": "yes"}')
    assert rig.repo._read(path) and rig.repo.answer("Example Corp", _ATTEST) is None


def test_the_same_attestation_is_a_new_question_on_each_posting(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    resolver = ResolveService(
        forms=rig.service, repository=rig.repo, candidate=lambda: rig.candidate, save_profile=lambda _: None,
        port=None, outcomes=None,  # type: ignore[arg-type]  # neither is used to ask
    )  # fmt: skip
    asked: list[Any] = []
    for job_id in ("job-0", "job-1"):
        job = rig.job.model_copy(update={"job_id": job_id})
        asked += resolver.questions([Parked(job, make_pair(job_id), (_ASKED,))])

    assert len({question["id"] for question in asked}) == 2


def test_a_long_attestation_answered_under_its_cut_label_is_found_and_not_written_down(tmp_path: Path) -> None:
    """The question reaches the owner cut to 200 characters, so the answer comes back under that."""
    rig = _Rig(tmp_path)
    full = "Please tick to show the statements above are yours. " + "More terms of this application. " * 8
    full += "— choose one: yes / no"
    rig.repo.begin_posting("job-0")
    rig.repo.save_answer("Example Corp", full[:200], "yes")

    assert rig.repo.answer("Example Corp", full) == "yes"
    assert not list((tmp_path / "data").rglob("answers/*.json"))
