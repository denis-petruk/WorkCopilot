"""The whole page in real Chrome: from the key to the owner's own Submit, with a scripted run and a synthetic résumé.

Set WORKCOPILOT_SCREENSHOTS to a folder to keep pictures of each step.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import pytest
from patchright.sync_api import Page
from patchright.sync_api import sync_playwright as start_runtime

from job_automation.entrypoints import _owner
from tests.support.offline_chrome import OFFLINE_ARGS
from tests.support.web_rig import HOSTILE, KEY, RESUME, ScriptedRun, resume_pdf, serving

_SHOTS = os.environ.get("WORKCOPILOT_SCREENSHOTS")
_TITLE = "Python Developer" if _SHOTS else HOSTILE  # pictures show ordinary data; the check run is hostile
_FORMATTED = RESUME.replace("alex@example.test |", "Toronto, ON, Canada | alex@example.test |").replace(
    "Built internal tools in Python.", "Built **internal** tools in Python."
) + "\n## Interests\n\n**Robotics** club\n"


def _shoot(tab: Page, name: str, *, whole: bool = False) -> None:
    """Keep a desk and a phone picture of this step when a screenshot folder is set."""
    if not _SHOTS:
        return
    sizes: tuple[tuple[int, int, Literal["light", "dark"], str], ...] = (
        (1100, 860, "light", "desk"), (390, 800, "dark", "phone"),
    )  # fmt: skip
    for width, height, scheme, label in sizes:
        tab.set_viewport_size({"width": width, "height": height})
        tab.emulate_media(color_scheme=scheme)
        tab.screenshot(path=f"{_SHOTS}/{name}-{label}.png", full_page=whole)
    tab.set_viewport_size({"width": 1100, "height": 860})


@contextmanager
def _opened(monkeypatch: pytest.MonkeyPatch, run: ScriptedRun) -> Iterator[Page]:
    """The page in Chrome; any script error or blocked resource fails the test."""
    monkeypatch.setattr(_owner, "chrome_found", lambda: True)
    problems: list[str] = []
    with serving(monkeypatch, run) as running, start_runtime() as runtime:
        browser = runtime.chromium.launch(channel="chrome", args=OFFLINE_ARGS)
        tab = browser.new_page(viewport={"width": 1100, "height": 860}, device_scale_factor=2)
        tab.set_default_timeout(10_000)
        tab.on("pageerror", lambda error: problems.append(str(error)))
        tab.on("console", lambda message: problems.append(message.text) if "Content Security" in message.text else None)
        tab.goto(running.server.url)
        yield tab
        browser.close()
    assert not problems, problems


def _shown_steps(tab: Page) -> list[str]:
    shown = tab.evaluate("[...document.querySelectorAll('main > section')].filter((s) => !s.hidden).map((s) => s.id)")
    return list(shown)


def _key_and_resume(tab: Page, folder: Path, name: str = "Alex Example") -> None:
    assert "token" not in tab.url
    key_box = tab.get_by_label("NVIDIA key")  # masked, but not a password field Chrome offers to save
    assert key_box.evaluate("e => [e.type, getComputedStyle(e).webkitTextSecurity]") == ["text", "disc"]
    link = tab.get_by_role("link", name="build.nvidia.com")
    assert [link.get_attribute(name) for name in ("href", "target", "rel")] == [
        "https://build.nvidia.com", "_blank", "noopener noreferrer",
    ]  # fmt: skip
    tab.evaluate("document.fonts.ready")
    assert tab.evaluate("document.fonts.check('20px \"IM FELL English\"')")  # served from this computer
    _shoot(tab, "1-key")
    key_box.fill(KEY)
    tab.get_by_role("button", name="Save the key").click()

    upload = tab.get_by_label("Your résumé, as a PDF")
    upload.wait_for()
    assert KEY not in tab.content() and _shown_steps(tab)[0] == "resume-step"
    _shoot(tab, "2-resume")
    file = folder / "resume.pdf"
    file.write_bytes(resume_pdf(_FORMATTED))
    upload.set_input_files(str(file))
    tab.get_by_role("button", name="Open it").click()

    tab.get_by_text("What’s your name?").wait_for()  # asked once: it has to come out before anything is sent
    assert _shown_steps(tab)[0] == "name-step"
    _shoot(tab, "2b-name")
    tab.get_by_label("Your full name").fill(name)
    tab.get_by_role("button", name="That’s me").click()


def _place(tab: Page) -> None:
    """Where the owner lives is typed, never read off the résumé; the two questions follow the country."""
    tab.locator("#contacts").get_by_label("City").fill("Toronto")
    tab.locator("#contacts").get_by_label("Country").fill("Canada")
    tab.locator("#contacts").get_by_label("Country").press("Tab")


def _check(tab: Page) -> None:
    """The one screen: contacts, the two questions, and what is sent, closed until it is opened."""
    tab.get_by_text("Did it get you right?").wait_for()
    assert _shown_steps(tab)[0] == "check-step"
    assert tab.locator("#contacts").get_by_label("Email").input_value() == "alex@example.test"
    _place(tab)
    allowed = tab.get_by_label("Are you allowed to work in Canada?")
    sponsorship = tab.get_by_label("Will you need sponsorship there?")
    assert (allowed.input_value(), sponsorship.input_value()) == ("", "")  # nothing is preselected
    assert not tab.locator("#sent-lines").is_visible() and not tab.locator("#kept-lines").is_visible()
    _shoot(tab, "3-check", whole=True)
    tab.locator("#sent-count").click()
    assert "alex" not in tab.locator("#sent-lines").inner_text().casefold()
    assert tab.locator("#sent-lines input:checked").count() == 0
    tab.locator("#kept-count").click()
    assert "alex@example.test" in tab.locator("#kept-lines").inner_text()
    for box in ("#sent-lines", "#kept-lines"):
        rows = tab.locator(box).inner_text().splitlines()
        assert rows and not [row for row in rows if "*" in row or row.lstrip().startswith(("-", "#"))]
    ticks = tab.locator("#kept-lines label")  # name and contacts have none
    assert [text.split("\n")[0] for text in ticks.all_inner_texts()] == ["Interests", "Robotics club"]
    tab.get_by_label("Robotics club").check()
    _shoot(tab, "4-check-opened", whole=True)

    find = tab.locator("#check-form").get_by_role("button", name="Find me jobs")
    find.click()
    tab.get_by_text("Answer both questions about working there.").wait_for()
    allowed.select_option("yes")
    sponsorship.select_option("no")
    find.click()


def _heading(tab: Page, text: str) -> None:
    tab.locator("#decision-title", has_text=text).wait_for()
    assert tab.evaluate("document.activeElement.id") == "decision-title"
    assert tab.title().startswith("(1)") and tab.locator("#status").inner_text() == "Your turn"


def _review(tab: Page) -> None:
    _heading(tab, "Happy with these?")
    assert tab.evaluate("window.pwned") is None and tab.locator("#events img, #decision img").count() == 0
    assert _TITLE in tab.locator("#decision").inner_text()
    links = tab.get_by_role("link", name="Open the PDF")
    assert links.count() == 2 and [link.get_attribute("target") for link in links.all()] == ["_blank", "_blank"]
    papers = tab.locator("#decision .papers").inner_text()
    assert not [line for line in papers.splitlines() if "*" in line or line.lstrip().startswith(("-", "#"))]
    assert tab.locator("#decision input, #decision textarea, #decision select").count() == 0  # nothing to type
    assert tab.get_by_role("button", name="Skip this job").is_visible()
    _shoot(tab, "5-approve", whole=True)
    tab.get_by_role("button", name="Use both").click()


def _submitted_jobs_cross_the_line(tab: Page) -> None:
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
        assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth"), width


def test_a_person_can_go_from_the_key_to_their_own_submit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    run = ScriptedRun(_TITLE)
    with _opened(monkeypatch, run) as tab:
        _key_and_resume(tab, tmp_path)
        _check(tab)
        _review(tab)
        _heading(tab, "press Submit in Chrome")
        assert "What salary do you expect?" in tab.locator("#decision").inner_text()
        assert tab.get_by_role("button", name="Submit", exact=True).count() == 0
        _shoot(tab, "6-submit", whole=True)
        run.clicked.set()  # the owner presses Submit in the other window

        tab.get_by_text("That’s all of them. No matching jobs left.").wait_for()
        assert tab.locator("#status").inner_text() == "Done" and tab.title() == "WorkCopilot"
        assert not tab.locator("#stop").is_visible() and not tab.locator("#decision").is_visible()
        _submitted_jobs_cross_the_line(tab)
        _shoot(tab, "7-finished", whole=True)

        tab.get_by_role("button", name="Change my details").click()
        saved = tab.get_by_label("Are you allowed to work in Canada?")
        saved.wait_for()
        assert saved.input_value() == "yes"  # the answers are kept
        _shoot(tab, "8-details", whole=True)
    assert run.answers == [True, True] and run.search == ("", "")


def test_stop_ends_the_run_and_the_status_line_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    run = ScriptedRun(_TITLE)
    with _opened(monkeypatch, run) as tab:
        _key_and_resume(tab, tmp_path)
        _check(tab)
        _heading(tab, "Happy with these?")
        tab.get_by_role("button", name="Stop here").click()
        tab.locator("#run-message", has_text="Stopped.").wait_for()
        tab.wait_for_function("document.getElementById('status').textContent === 'Done'")
        assert not tab.locator("#decision").is_visible() and tab.locator("#start").is_visible()  # it can start again
    assert run.stopped and run.answers == []


def test_a_name_that_is_not_in_the_resume_is_asked_for_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with _opened(monkeypatch, ScriptedRun(_TITLE)) as tab:
        _key_and_resume(tab, tmp_path, name="Someone Else")
        tab.get_by_text("That name isn’t in your résumé.").wait_for()
        tab.get_by_label("Your full name").fill("Alex Example")
        tab.get_by_role("button", name="That’s me").click()
        tab.get_by_text("Did it get you right?").wait_for()
        assert tab.locator("#contacts").get_by_label("Name", exact=True).input_value() == "Alex Example"


def test_a_corrected_name_shows_the_lines_again_and_keeps_what_was_typed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    other = _FORMATTED + "\n- Zephyrine Quillfeather presented the tools to 40 people at the town meeting.\n"
    monkeypatch.setattr("tests.entrypoints.test_web_flow_browser._FORMATTED", other)
    with _opened(monkeypatch, ScriptedRun(_TITLE)) as tab:
        _key_and_resume(tab, tmp_path)
        tab.get_by_text("Did it get you right?").wait_for()
        tab.locator("#sent-count").click()
        assert "Quillfeather" in tab.locator("#sent-lines").inner_text()
        tab.locator("#sent-lines input").last.check()
        tab.locator("#contacts").get_by_label("Name", exact=True).fill("Zephyrine Quillfeather")
        _place(tab)
        tab.get_by_label("Are you allowed to work in Canada?").select_option("yes")
        tab.get_by_label("Will you need sponsorship there?").select_option("no")
        tab.locator("#check-form").get_by_role("button", name="Find me jobs").click()
        tab.get_by_text("You changed your name").wait_for()
        assert "Quillfeather" not in tab.locator("#sent-lines").inner_text()
        assert tab.get_by_label("Are you allowed to work in Canada?").input_value() == "yes"
        assert tab.locator("#contacts").get_by_label("Name", exact=True).input_value() == "Zephyrine Quillfeather"
