"""From the key to the one button: what is asked, what leaves this computer and when."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from job_automation.candidate.domain.identity import candidate_identifiers
from job_automation.candidate.domain.models import Candidate
from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared import llm_retry
from job_automation.shared.egress import mask
from job_automation.shared.llm import LLMRequest, LLMResult, LLMUnavailable
from tests.support.web_rig import (
    KEY,
    PDF_HEADERS,
    RESUME,
    Page,
    ScriptedRun,
    SyntheticExtract,
    began,
    resume_pdf,
    serving,
)

_TITLE_FIRST = RESUME.replace("# Alex Example", "Python Developer\nZephyrine Quillfeather").replace(
    "alex@", "hello@"  # nothing confirms the name
)


def _saved() -> Candidate:
    found = bootstrap.build_intake_container(AppSettings()).service.active_candidate()
    assert found is not None
    return found


def _shown(rows: list[dict[str, Any]]) -> list[str]:
    return [row["shown"] for row in rows]


def _refused(page: Page, body: dict[str, Any]) -> str:
    status, _, reply = page.request("POST", "/api/begin", body)
    assert status == 409
    return str(json.loads(reply)["error"])


def test_one_screen_and_one_button_and_nothing_is_sent_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    run, model = ScriptedRun(), SyntheticExtract()
    with serving(monkeypatch, run, model) as page:
        assert page.state()["step"] == "key"
        assert page.request("POST", "/api/resume", resume_pdf(), headers=PDF_HEADERS)[0] == 409
        assert page.post("/api/key", {"key": KEY})["step"] == "resume"
        assert page.load()["step"] == "check"
        shown = page.details()
        assert {row["key"]: row["value"] for row in shown["contacts"]}["email"] == "alex@example.test"
        assert shown["work"] == [{"country": "", "authorized": "", "sponsorship": ""}]  # nothing is preselected
        assert "Built internal tools in Python." in _shown(shown["sent"])  # as a person reads it, without "- "
        assert "alex" not in " ".join(_shown(shown["sent"])).casefold()
        assert "alex@example.test" in " ".join(_shown(shown["kept"]))

        for answers in ({"authorized": ""}, {"sponsorship": ""}, {"authorized": "maybe"}):
            assert "Answer both questions" in _refused(page, page.form(**answers))
        assert "Which country" in _refused(page, page.form(country="Atlantis"))
        assert "full name" in _refused(page, page.form(name="Alex"))
        assert model.sent == [] and page.state()["run"]["status"] == "idle"

        page.post("/api/begin", page.form(phone_number="+1 416 555 0100"))
        page.decision("review")
        assert model.sent and not any("alex" in text.casefold() or "0100" in text for text in model.sent)
        assert run.search == ("", "")  # the titles and the country come from the résumé

    saved = _saved()
    assert saved.intake_status == "ready" and saved.personal_info.phone_number
    (answer,) = saved.application_profile.work_authorizations
    assert (answer.country_code, answer.authorized, answer.requires_sponsorship) == ("CA", True, False)
    assert answer.source == "human_confirmed"


def test_a_second_visit_asks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as page:
        began(page)
        page.decision("review")
    run, model = ScriptedRun(), SyntheticExtract()
    with serving(monkeypatch, run, model) as page:
        assert page.post("/api/key", {"key": KEY})["step"] == "ready"  # this test's password store starts empty
        page.post("/api/begin", {"title": "Python Developer", "location": "CA"})
        page.decision("review")
        assert run.search == ("Python Developer", "CA") and model.sent == []


def test_the_name_is_asked_once_and_taken_out(monkeypatch: pytest.MonkeyPatch) -> None:
    model = SyntheticExtract()
    with serving(monkeypatch, ScriptedRun(), model) as page:
        page.post("/api/key", {"key": KEY})
        assert page.post("/api/resume", resume_pdf(_TITLE_FIRST))["step"] == "name"
        assert page.request("POST", "/api/begin", page.form())[0] == 409
        assert page.request("POST", "/api/name", {"name": "Somebody Else"})[0] == 409  # not in this résumé
        assert model.sent == []
        assert page.post("/api/name", {"name": "Zephyrine Quillfeather"})["step"] == "check"
        assert "quillfeather" not in " ".join(_shown(page.details()["sent"])).casefold()
        page.post("/api/begin", page.form())
        page.decision("review")
    assert model.sent and not any("quillfeather" in text.casefold() for text in model.sent)
    assert _saved().personal_info.last_name == "Quillfeather"


def test_a_line_the_owner_holds_back_is_never_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    model = SyntheticExtract()
    with serving(monkeypatch, ScriptedRun(), model) as page:
        page.post("/api/key", {"key": KEY})
        page.load()
        private = [row["line"] for row in page.details()["sent"] if "Built internal tools" in row["line"]]
        assert private
        page.post("/api/begin", page.form() | {"private": private})
        page.decision("review")
    assert model.sent and not any("Built internal tools" in text for text in model.sent)


def test_a_name_corrected_on_the_check_screen_hides_the_lines_again_before_anything_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner gives one name, and another one on the check screen."""
    wrong = RESUME.replace("Built internal tools", "Quillfeather rota: built internal tools")
    wrong += "\n- Zephyrine Quillfeather presented the tools to 40 people at the town meeting.\n"
    model = SyntheticExtract()
    with serving(monkeypatch, ScriptedRun(), model) as page:
        page.post("/api/key", {"key": KEY})
        assert page.load(wrong)["step"] == "check"
        assert "quillfeather" in str(page.details()["sent"]).casefold()  # what the owner sees and corrects
        form = page.form(name="Zephyrine Quillfeather")
        assert "taken out" in _refused(page, form)
        assert model.sent == [] and page.state()["run"]["status"] == "idle"
        assert "quillfeather" not in str(page.details()["sent"]).casefold()
        assert "lines below have changed" in _refused(page, form | {"private": ["a line that is not shown"]})
        page.post("/api/begin", form)
        page.decision("review")
    assert model.sent and not any("quillfeather" in text.casefold() for text in model.sent)
    saved = _saved()
    assert saved.personal_info.last_name == "Quillfeather"
    later, _ = mask("Letter by Zephyrine Quillfeather, called Zephyrine", candidate_identifiers(saved))
    assert "quillfeather" not in later.casefold() and "zephyrine" not in later.casefold()


def test_a_kept_work_line_can_be_sent_and_a_personal_one_cannot(monkeypatch: pytest.MonkeyPatch) -> None:
    text = RESUME + "\n## Interests\n\n**Robotics** club\n\n**Alex** paints\n"
    model = SyntheticExtract()
    with serving(monkeypatch, ScriptedRun(), model) as page:
        page.post("/api/key", {"key": KEY})
        page.load(text)
        kept = {row["shown"]: row for row in page.details()["kept"]}
        assert not any(mark in shown for shown in kept for mark in ("*", "#"))
        club = next(row for shown, row in kept.items() if "Robotics" in shown)
        fixed = [row["line"] for shown, row in kept.items() if "Alex" in shown or "@" in shown]
        assert club["tick"] and len(fixed) >= 3 and not any(r["tick"] for r in kept.values() if r["line"] in fixed)
        for line in (*fixed, "a line that is not in the résumé"):  # a forged request
            assert "can’t be sent" in _refused(page, page.form() | {"released": [club["line"], line]})
        assert model.sent == []
        page.post("/api/begin", page.form() | {"released": [club["line"]]})
        page.decision("review")
    assert model.sent and "Robotics" in model.sent[0]
    assert not any("alex" in text.casefold() for text in model.sent)


def _stop(page: Page) -> None:
    page.decision("review")
    page.post("/api/stop", {})
    page.server.run.join(10)


def test_a_new_resume_keeps_the_other_countries_and_the_contacts_it_lacks(monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as page:
        began(page)
        _stop(page)
        form = page.form(street="1 Sample Street")
        form["work"].append({"country": "United States", "authorized": "no", "sponsorship": "yes"})
        page.post("/api/details", form)
        assert len(page.details()["work"]) == 2

        assert page.load(RESUME + "Extra line\n")["step"] == "check"
        contacts = {row["key"]: row["value"] for row in page.details()["contacts"]}
        assert contacts["street"] == "1 Sample Street" and len(page.details()["work"]) == 1  # one country is asked
        page.post("/api/begin", page.form(authorized="no", sponsorship="yes"))
        page.decision("review")
    answers = {a.country_code: a.authorized for a in _saved().application_profile.work_authorizations}
    assert answers == {"CA": False, "US": False}


def test_a_place_without_an_answer_is_not_searched(monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as page:
        began(page)
        _stop(page)
        assert "if you can work there" in _refused(page, {"title": "", "location": "US"})


class _Slow(SyntheticExtract):
    def __init__(self, outcome: str) -> None:
        super().__init__()
        self.outcome, self.reading, self.go_on = outcome, threading.Event(), threading.Event()

    async def invoke(self, request: LLMRequest, schema: Any) -> LLMResult:
        self.reading.set()
        while not self.go_on.is_set():
            await asyncio.sleep(0.01)
        if self.outcome == "down":
            raise LLMUnavailable("synthetic")
        return await super().invoke(request, schema)


def test_stop_while_the_resume_is_read_confirms_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    model, run = _Slow("ok"), ScriptedRun()
    with serving(monkeypatch, run, model) as page:
        began(page)
        assert model.reading.wait(10)
        assert page.request("POST", "/api/key", {"key": KEY})[0] == 409  # nothing changes under a running search
        page.post("/api/stop", {})
        page.server.run.join(5)
        assert page.state()["run"]["status"] == "finished" and page.state()["step"] == "check"
        model.go_on.set()
    assert run.search == ("", "") and run.answers == []


def test_a_resume_that_cannot_be_read_says_why_and_keeps_the_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    model = _Slow("down")
    model.go_on.set()
    monkeypatch.setattr(llm_retry, "WAIT_S", 0.0)
    with serving(monkeypatch, ScriptedRun(), model) as page:
        began(page)
        page.server.run.join(10)
        state = page.state()
        assert state["run"]["status"] == "failed" and "NVIDIA didn’t answer" in state["run"]["message"]
        assert state["step"] == "check"


def test_nothing_is_left_of_the_upload_before_the_button(monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as page:
        page.post("/api/key", {"key": KEY})
        page.load()
    root = Path(os.environ["JOB_AGENT_APP_DATA_ROOT"])
    assert not [path for path in root.rglob("*") if path.is_file() and path.read_bytes().startswith(b"%PDF")]


def test_an_older_profile_needs_the_resume_again(monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as page:
        began(page)
        page.decision("review")
    with SQLiteDatabase(AppSettings().app_data_root / "application.db").transaction() as connection:
        connection.execute("UPDATE candidates SET schema_version = 2")
    with serving(monkeypatch, ScriptedRun()) as page:
        page.post("/api/key", {"key": KEY})
        assert page.state()["step"] == "resume" and page.state()["outdated"]
        assert page.request("POST", "/api/begin", {"title": "", "location": ""})[0] == 409


def test_citizenship_is_read_from_the_resume_shown_and_never_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    model, stated = SyntheticExtract(), RESUME.replace("## ", "Citizenship: Brazil\nNotice period: 4 weeks\n\n## ", 1)
    with serving(monkeypatch, ScriptedRun(), model) as page:
        page.post("/api/key", {"key": KEY})
        page.load(stated)
        shown = {row["key"]: row["value"] for row in page.details()["contacts"]}
        assert shown["citizenship"] == "Brazil" and "Citizenship: Brazil" in _shown(page.details()["kept"])
        page.post("/api/begin", page.form())
        page.decision("review")
    assert model.sent and not any("brazil" in text.casefold() for text in model.sent)
    assert _saved().personal_info.citizenship == "Brazil" and _saved().application_profile.notice_days == 28


def test_citizenship_may_stay_empty_be_two_countries_or_be_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as page:
        began(page)
        _stop(page)
        assert _saved().personal_info.citizenship is None  # nothing in the résumé, nothing typed
        page.post("/api/details", page.form(citizenship="usa, India"))
        assert _saved().personal_info.citizenship == "United States, India"
        assert "Which country" in str(page.request("POST", "/api/details", page.form(citizenship="Narnia"))[2])


def test_the_page_says_when_the_resume_has_no_linkedin_link(monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as page:
        page.post("/api/key", {"key": KEY})
        page.load()
        assert page.details()["linkedin"] is False
        page.load(RESUME.replace("(555) 010-0100", "(555) 010-0100 | linkedin.com/in/alex-example"))
        assert page.details()["linkedin"] is True
        page.post("/api/begin", page.form())
        page.decision("review")
        _stop(page)
        assert page.details()["linkedin"] is True  # also in "my details", from the profile
