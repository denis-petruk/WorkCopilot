"""ChromePage on the Greenhouse-like fixture: stable ids and aria-labelledby labels (real Chrome, skipped if absent)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest

from job_automation.forms.domain.page import FormField
from job_automation.infrastructure.browser.chrome_page import ChromePage

_HTML = (Path(__file__).parents[2] / "fixtures" / "forms" / "greenhouse_form.html").read_text(encoding="utf-8")
T = TypeVar("T")


def _run(scenario: Callable[[Any, ChromePage], Awaitable[T]]) -> T:
    from patchright.async_api import Error  # noqa: PLC0415
    from patchright.async_api import async_playwright as start_runtime  # noqa: PLC0415

    async def go() -> T:
        async with start_runtime() as runtime:
            try:
                browser = await runtime.chromium.launch(channel="chrome")
            except Error:
                pytest.skip("Chrome is not installed")
            tab = await browser.new_page()
            await tab.set_content(_HTML)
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
