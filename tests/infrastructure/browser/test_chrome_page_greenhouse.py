"""ChromePage on the Greenhouse-like fixture: stable ids and aria-labelledby labels (real Chrome, skipped if absent)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest

from job_automation.forms.domain.page import FormField, detect_challenge
from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser.chrome_page import ChromePage
from tests.support.forms_rig import _Rig
from tests.support.sample_data import make_pair

_HTML = (Path(__file__).parents[2] / "fixtures" / "forms" / "greenhouse_form.html").read_text(encoding="utf-8")
T = TypeVar("T")


def _run(scenario: Callable[[Any, ChromePage], Awaitable[T]], html: str = _HTML) -> T:
    from patchright.async_api import Error  # noqa: PLC0415
    from patchright.async_api import async_playwright as start_runtime  # noqa: PLC0415

    async def go() -> T:
        async with start_runtime() as runtime:
            try:
                browser = await runtime.chromium.launch(channel="chrome")
            except Error:
                pytest.skip("Chrome is not installed")
            tab = await browser.new_page()
            await tab.route("**/*", lambda route: route.abort())
            await tab.set_content(html)
            try:
                return await scenario(tab, ChromePage(tab))
            finally:
                await browser.close()

    return asyncio.run(go())


def _by_label(fields: tuple[FormField, ...], label: str) -> FormField:
    return next(f for f in fields if f.label == label)


def test_resnapshot_after_inserted_widget_keeps_phone_id() -> None:
    """S33-01"""

    async def scenario(tab: Any, page: ChromePage) -> tuple[Any, ...]:
        first = (await page.snapshot()).fields
        await tab.evaluate("window.insertCountrySearch()", isolated_context=False)
        second = (await page.snapshot()).fields
        phone = _by_label(second, "Phone")
        await page.fill(phone.id, "+15550100")
        values = await tab.evaluate(
            "() => [document.getElementById('phone').value, document.getElementById('country-search').value]"
        )
        return first, second, _by_label(first, "Phone").id, phone.id, values

    first, second, before, after, values = _run(scenario)
    assert before == after
    ids2 = [f.id for f in second]
    assert len(set(ids2)) == len(ids2)
    inserted = _by_label(second, "Search country").id
    assert inserted not in {f.id for f in first}
    assert values == ["+15550100", ""]


def test_cloned_node_with_copied_ja_id_gets_new_id() -> None:
    """S33-01"""

    async def scenario(tab: Any, page: ChromePage) -> tuple[Any, ...]:
        first = (await page.snapshot()).fields
        await tab.evaluate("window.cloneInput()", isolated_context=False)
        return first, (await page.snapshot()).fields

    first, second = _run(scenario)
    ids = [f.id for f in second]
    assert len(set(ids)) == len(ids) == len(first) + 1
    assert [f.id for f in second if f.label == "Nickname"][0] == _by_label(first, "Nickname").id


def _labels() -> dict[str, str]:
    async def scenario(tab: Any, page: ChromePage) -> dict[str, str]:
        return {f.id: f.label for f in (await page.snapshot()).fields}

    return _run(scenario)


def test_aria_labelledby_single_id_resolves_label() -> None:
    """S33-02"""
    assert "First name" in _labels().values()


def test_aria_labelledby_multi_id_joins_in_order() -> None:
    """S33-02"""
    assert "Why us? (max 100 words)" in _labels().values()


def test_aria_labelledby_dangling_ids_fall_back() -> None:
    """S33-02"""
    assert "Email" in _labels().values()


def test_greenhouse_fixture_has_no_empty_labels() -> None:
    """S33-02"""
    labels = _labels()
    assert labels and [i for i, label in labels.items() if not label] == []


def test_native_controls_unchanged_on_greenhouse_fixture() -> None:
    """S33-04"""

    async def scenario(tab: Any, page: ChromePage) -> tuple[Any, ...]:
        fields = (await page.snapshot()).fields
        by = {f.label: f for f in fields}
        await page.fill(by["Country"].id, "Canada")
        await page.fill(by["Note"].id, "hello")
        await page.fill(by["Nickname"].id, "nick")
        await page.fill(by["I agree"].id, "true")
        await page.fill(by["Remote"].id, "true")
        await page.upload(by["Resume"].id, str(Path(__file__)))
        got = await tab.evaluate(
            "() => ['sel','note','plain','agree','remote'].map(i => { const e = document.getElementById(i);"
            " return e.type === 'checkbox' || e.type === 'radio' ? e.checked : e.value; })"
            ".concat([document.getElementById('cv').files.length])"
        )
        return by, got

    by, got = _run(scenario)
    assert (by["Country"].kind, by["Country"].options) == ("select", ("Select", "United States", "Canada"))
    assert [by[k].kind for k in ("Note", "Nickname", "I agree", "Remote", "Resume")] == [
        "textarea", "text", "checkbox", "checkbox", "file",
    ]  # fmt: skip
    assert got == ["ca", "hello", "nick", True, True, 1]


def test_final_submit_and_continue_controls_remain_unclicked(tmp_path: Path) -> None:
    """A real browser fills synthetic Greenhouse data, then stops before the final control."""
    html = """
    <form onsubmit="window.submitEvents++; event.preventDefault()">
      <label for="fn">First name</label><input id="fn" required>
      <label for="em">Email</label><input id="em" type="email" required>
      <label for="rs">Resume</label><input id="rs" type="file" required>
      <label for="cl">Cover Letter</label><input id="cl" type="file" required>
      <button type="button" onclick="window.nextEvents++">Continue</button>
      <button type="submit">Continue and submit</button>
    </form>
    <script>window.nextEvents = 0; window.submitEvents = 0;</script>
    """
    resume, letter = tmp_path / "synthetic-resume.pdf", tmp_path / "synthetic-letter.pdf"
    resume.write_bytes(b"%PDF-1.0 Synthetic resume")
    letter.write_bytes(b"%PDF-1.0 Synthetic cover letter")
    rig = _Rig(tmp_path)
    rig.gate.set_review(True)

    async def scenario(tab: Any, page: ChromePage) -> None:
        step = await rig.service.fill(
            page, rig.job, make_pair("job-0"), None, resume_path=str(resume), letter_path=str(letter)
        )
        final = await page.snapshot()
        assert step.status == "review" and final.final and not final.has_next_button
        assert _by_label(final.fields, "First name").value == "Mina"
        assert _by_label(final.fields, "Email").value == "mina@example.test"
        assert _by_label(final.fields, "Resume").value == resume.name
        assert _by_label(final.fields, "Cover Letter").value == letter.name
        with pytest.raises(PageError):
            await page.advance()
        assert await tab.evaluate("() => [window.nextEvents, window.submitEvents]", isolated_context=False) == [0, 0]

    _run(scenario, html)


def test_navigation_only_accepts_unique_non_submit_button() -> None:
    html = """
    <form onsubmit="window.submitEvents++; event.preventDefault()">
      <button type="submit">Continue</button>
      <button type="button" onclick="window.nextEvents++">Next step</button>
    </form>
    <script>window.nextEvents = 0; window.submitEvents = 0;</script>
    """

    async def scenario(tab: Any, page: ChromePage) -> None:
        assert (await page.snapshot()).has_next_button
        await page.advance()
        await tab.locator('button[type="button"]').evaluate("e => e.remove()", isolated_context=False)
        assert not (await page.snapshot()).has_next_button
        with pytest.raises(PageError):
            await page.advance()
        assert await tab.evaluate("() => [window.nextEvents, window.submitEvents]", isolated_context=False) == [1, 0]

    _run(scenario, html)


def test_active_challenge_pauses_without_interactions() -> None:
    html = """
    <div id="captcha-challenge">Human verification</div>
    <div id="cookie-banner"><button type="button" onclick="window.clicks++">Accept all</button></div>
    <input role="combobox" onclick="window.clicks++">
    <button type="button" onclick="window.clicks++">Next</button>
    <script>window.clicks = 0;</script>
    """

    async def scenario(tab: Any, page: ChromePage) -> None:
        assert detect_challenge(await page.snapshot())
        assert await page.captcha_status() == "unclear"
        with pytest.raises(PageError):
            await page.advance()
        await tab.locator("#captcha-challenge").evaluate("e => e.remove()", isolated_context=False)
        assert await page.captcha_status() == "success"
        assert await tab.evaluate("() => window.clicks", isolated_context=False) == 0

    _run(scenario, html)


def test_greenhouse_destination_must_keep_selected_origin_and_posting() -> None:
    selected = "https://job-boards.greenhouse.io/test-board/jobs/123"
    other_origin = "https://unrelated.example.test/test-board/jobs/123"
    other_job = "https://job-boards.greenhouse.io/test-board/jobs/456"
    html = '<label for="em">Email</label><input id="em"><input type="file" aria-label="Resume">'

    async def scenario(tab: Any, _: ChromePage) -> None:
        for url in (selected, other_origin, other_job):
            await tab.route(url, lambda route: route.fulfill(body=html, content_type="text/html"))
        page = ChromePage(tab, expected_greenhouse_url=selected)
        await tab.goto(selected)
        fields = (await page.snapshot()).fields
        email, resume = _by_label(fields, "Email"), _by_label(fields, "Resume")
        await page.fill(email.id, "synthetic@example.test")
        for url in (other_origin, other_job):
            await tab.goto(url)
            for operation in (
                lambda: page.fill(email.id, "synthetic@example.test"),
                lambda: page.upload(resume.id, "must-not-be-read.pdf"),
                page.snapshot,
            ):
                with pytest.raises(PageError) as error:
                    await operation()
                assert error.value.code == "unexpected_destination"
            assert await tab.locator("#em").input_value() == ""

    _run(scenario)


def test_greenhouse_denial_status_blocks_form_access() -> None:
    selected = "https://job-boards.greenhouse.io/test-board/jobs/123"

    async def scenario(tab: Any, _: ChromePage) -> None:
        await tab.route(selected, lambda route: route.fulfill(status=429, body="<input id='em'>"))
        page = ChromePage(tab, expected_greenhouse_url=selected)
        await tab.goto(selected)
        with pytest.raises(PageError) as error:
            await page.snapshot()
        assert error.value.code == "navigation_rejected"

    _run(scenario)
