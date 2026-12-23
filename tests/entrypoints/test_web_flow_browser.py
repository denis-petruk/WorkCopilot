"""The whole page in real Chrome: setup to handoff, with a scripted run and a synthetic résumé.

Set WORKCOPILOT_SCREENSHOTS to a folder to keep pictures of each step.
"""

from __future__ import annotations

import json
import os
from functools import partial
from pathlib import Path
from typing import Any, Literal

import pytest
from patchright.sync_api import Page
from patchright.sync_api import sync_playwright as start_runtime

from job_automation.entrypoints import _web_owner, app
from job_automation.forms.domain.fill import GENERAL
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from tests.support.offline_chrome import OFFLINE_ARGS
from tests.support.web_rig import HOSTILE, KEY, PDF_HEADERS, ScriptedRun, SyntheticExtract, resume_pdf, serving


def _shoot(tab: Page, shots: str | None, name: str) -> None:
    """Keep a desk and a phone picture of this step when a screenshot folder is set."""
    if not shots:
        return
    sizes: tuple[tuple[int, int, Literal["light", "dark"], str], ...] = (
        (1100, 860, "light", "desk"), (390, 800, "dark", "phone"),
    )  # fmt: skip
    for width, height, scheme, label in sizes:
        tab.set_viewport_size({"width": width, "height": height})
        tab.emulate_media(color_scheme=scheme)
        tab.screenshot(path=f"{shots}/{name}-{label}-{scheme}.png")
    tab.set_viewport_size({"width": 1100, "height": 860})
    tab.emulate_media(color_scheme="light")


def _heading(tab: Page, text: str) -> None:
    tab.locator("#decision-title", has_text=text).wait_for()
    assert tab.evaluate("document.activeElement.id") == "decision-title"
    assert tab.title().startswith("(1)")


def _set_up(tab: Page, url: str, resume: Path, shots: str | None) -> None:
    """The key, the résumé, the lines to send and the profile."""
    tab.goto(url)
    assert "token" not in tab.url
    key_box = tab.get_by_label("NVIDIA key")  # masked, but not a password field Chrome offers to save
    assert key_box.evaluate("e => [e.type, getComputedStyle(e).webkitTextSecurity]") == ["text", "disc"]
    tab.get_by_label("NVIDIA key").fill(KEY)
    tab.get_by_role("button", name="Save the key").click()
    tab.get_by_text("Your key is saved.").wait_for()
    assert KEY not in tab.content()
    tab.evaluate("document.fonts.ready")
    assert tab.evaluate("document.fonts.check('20px \"IM FELL English\"')")  # served from this computer
    _shoot(tab, shots, "setup")

    tab.get_by_label("Your full name").fill("Alex Example")
    tab.get_by_label("Your résumé, as a PDF").set_input_files(str(resume))
    tab.get_by_role("button", name="Read my résumé").click()
    tab.get_by_text("Here’s what will be sent").wait_for()
    assert "alex@example.test" not in tab.locator("#sent-lines").inner_text()
    assert "alex@example.test" in tab.locator("#withheld-lines").inner_text()
    _shoot(tab, shots, "send")
    assert tab.locator("#send-form input:checked").count() == 0  # nothing is preselected
    tab.locator("#withheld-lines label", has_text="alex@example.test").locator("input").check()
    tab.get_by_role("button", name="Let me check again").click()
    tab.locator("#sent-lines label", has_text="[EMAIL]").wait_for()  # released, still masked
    assert "alex@example.test" not in tab.locator("#sent-lines").inner_text()
    tab.get_by_role("button", name="Send these lines").click()
    tab.get_by_text("Did it get you right?").wait_for()
    for label, value in (("First name", "Alex"), ("Last name", "Example"), ("Country", "Canada")):
        tab.locator("#fields").get_by_label(label).fill(value)
    if not tab.locator("#auths .auth").count():
        tab.get_by_role("button", name="Add a country").click()
    auth = tab.locator("#auths .auth").first
    auth.get_by_label("Country").fill("CA")
    auth.get_by_label("Allowed to work there?").select_option("yes")
    auth.get_by_label("Need sponsorship?").select_option("no")
    tab.get_by_role("button", name="Yes, that’s me").click()
    tab.get_by_text("Got it.").wait_for()
    assert tab.locator("#fields").get_by_label("Email").input_value() == "alex@example.test"
    tab.locator("#profile-form h3").first.scroll_into_view_if_needed()
    _shoot(tab, shots, "profile")


def _decide(tab: Page, run: ScriptedRun, title: str, shots: str | None) -> None:
    """Every question of one run, then the handoff."""
    tab.get_by_label("Where?", exact=True).fill("CA")
    tab.get_by_role("button", name="Start looking").click()
    _heading(tab, "Happy with these?")
    assert tab.evaluate("window.pwned") is None and tab.locator("#events img, #decision img").count() == 0
    assert title in tab.locator("#decision").inner_text()
    assert run.search == ("", "CA")  # empty title: every title of the résumé
    papers = tab.locator("#decision .papers").inner_text()
    assert not [line for line in papers.splitlines() if "*" in line or line.lstrip().startswith(("-", "#"))]
    _shoot(tab, shots, "review")
    assert tab.get_by_role("button", name="Skip this job").is_visible()
    # the writer never reads typed text, so the page offers no box that would be ignored
    assert tab.locator("#decision textarea").count() == 0
    unchanged = tab.get_by_text("The rewrite came out the same")
    assert unchanged.count() == 0
    tab.get_by_role("button", name="Try the letter again").click()
    unchanged.wait_for()  # the fake writer returns the same letter, as a rejected rewrite does
    tab.get_by_role("button", name="Use both").click()

    _heading(tab, "Quick question")
    tab.get_by_label("What salary do you expect?").fill("90000")
    _shoot(tab, shots, "question")
    tab.keyboard.press("Enter")
    _heading(tab, "Chrome needs you")
    tab.get_by_role("button", name="Done").click()
    _heading(tab, "press Submit in Chrome")
    assert tab.get_by_role("button", name="Submit", exact=True).count() == 0
    _shoot(tab, shots, "handoff")
    run.submitted.set()
    _heading(tab, "These aren’t finished")
    tab.get_by_role("button", name="Continue").click()
    tab.get_by_text("That’s everything for now.").wait_for()


def _assert_submitted_jobs_cross_the_line(tab: Page) -> None:
    """The red line is Submit: exactly the jobs the owner sent are drawn across it, clear of the words on a phone."""
    for width in (1100, 390):
        tab.set_viewport_size({"width": width, "height": 860})
        tab.wait_for_timeout(400)
        crossed, clear = tab.evaluate("""() => {
          const box = (e) => e.getBoundingClientRect(), line = box(document.querySelector('.line')).bottom;
          const sent = [...document.querySelectorAll('#blades path')].map(box).filter((b) => b.bottom > line);
          const words = box(document.getElementById('tally'));
          return [sent.length, sent.every((b) => b.left > words.right || b.bottom <= words.top)];
        }""")
        assert crossed == 1 and clear, width


def _change_a_saved_answer(tab: Page, shots: str | None) -> None:
    tab.set_viewport_size({"width": 1100, "height": 860})
    FileFormRepository(Path(os.environ["JOB_AGENT_APP_DATA_ROOT"])).save_answer(
        GENERAL, "what is your notice period? *", "two weeks"
    )
    tab.get_by_text("Show my saved answers").click()
    tab.get_by_text("Used whenever an employer asks this.").wait_for()
    box = tab.get_by_label("what is your notice period?")
    assert box.input_value() == "two weeks"
    box.fill("one month")
    tab.get_by_role("button", name="Save", exact=True).click()
    tab.get_by_text("Changed.").wait_for()
    _shoot(tab, shots, "answers")
    assert tab.title() == "WorkCopilot"
    tab.locator("#progress").scroll_into_view_if_needed()
    _shoot(tab, shots, "progress")


def test_a_person_can_go_from_setup_to_handoff(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(app, "load_resume", partial(app.load_resume, llm_port=SyntheticExtract()))
    monkeypatch.setattr(_web_owner, "chrome_found", lambda: True)
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(resume_pdf())
    shots = os.environ.get("WORKCOPILOT_SCREENSHOTS")
    title = "Python Developer" if shots else HOSTILE  # pictures show ordinary data; the check run is hostile
    run = ScriptedRun(title)
    run.rewrites_once = True

    with serving(monkeypatch, run) as running, start_runtime() as runtime:
        browser = runtime.chromium.launch(channel="chrome", args=OFFLINE_ARGS)
        tab = browser.new_page(viewport={"width": 1100, "height": 860}, device_scale_factor=2)
        problems: list[str] = []
        tab.on("pageerror", lambda error: problems.append(str(error)))
        tab.on("console", lambda message: problems.append(message.text) if "Content Security" in message.text else None)

        _set_up(tab, running.server.url, resume, shots)
        _decide(tab, run, title, shots)
        _assert_submitted_jobs_cross_the_line(tab)
        _change_a_saved_answer(tab, shots)
        browser.close()

    assert not problems, problems
    assert run.answers["handoff"] == "submitted" and run.answers["ask"] == "90000"


def test_nothing_is_left_of_the_upload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "load_resume", partial(app.load_resume, llm_port=SyntheticExtract()))
    with serving(monkeypatch, ScriptedRun()) as running:
        running.request("POST", "/api/key", {"key": KEY})
        data: Any = resume_pdf()
        status, _, body = running.request("POST", "/api/resume", data, headers=PDF_HEADERS)
        assert status == 200 and json.loads(body)["review"]["sent"] and not json.loads(body)["loaded"]
        confirmed = PDF_HEADERS | {"X-Private-Lines": "%5B%5D"}
        status, _, body = running.request("POST", "/api/resume", data, headers=confirmed)
        assert status == 200 and "review" not in json.loads(body) and json.loads(body)["loaded"]
        root = Path(os.environ["JOB_AGENT_APP_DATA_ROOT"])
        assert not list(root.glob("tmp*"))
