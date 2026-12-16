"""ChromePage comboboxes: option probe and option selection (real Chrome, skipped if absent; fake page for budgets)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest

from job_automation.forms.domain.page import FormField
from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser import chrome_page as mod
from job_automation.infrastructure.browser.chrome_page import ChromePage

_HTML = (Path(__file__).parents[2] / "fixtures" / "forms" / "greenhouse_react_select.html").read_text(encoding="utf-8")
T = TypeVar("T")
_LABELS = {
    "country": "Country",
    "sponsor": "Will you require sponsorship?",
    "prev": "Have you previously worked here?",
    "state": "State/Province",
    "learn": "How did you learn about us?",
}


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


def test_react_select_fields_snapshot_as_select_with_options() -> None:
    """S33-03"""

    async def scenario(tab: Any, page: ChromePage) -> tuple[Any, ...]:
        fields = (await page.snapshot()).fields
        state = await tab.evaluate(
            "() => Object.keys(window.__optionClicks).map(i => [i, document.getElementById(i).getAttribute"
            "('aria-expanded'), document.getElementById(i).value])",
            isolated_context=False,
        )
        return fields, state

    fields, state = _run(scenario)
    expected = {
        "Country": ("Canada", "United States", "United States Minor Outlying Islands"),
        "Will you require sponsorship?": ("Yes", "No"),
        "Have you previously worked here?": ("Yes", "No"),
        "State/Province": ("Alabama", "Alaska", "Arizona"),
        "How did you learn about us?": ("LinkedIn", "Referral", "Job board", "Other"),
    }
    for label, options in expected.items():
        field = _by_label(fields, label)
        assert (field.kind, field.options) == ("select", options)
    assert all(expanded != "true" and value == "" for _, expanded, value in state)


def test_react_select_fill_clicks_exact_option() -> None:
    """S33-03"""

    async def scenario(tab: Any, page: ChromePage) -> Any:
        fields = (await page.snapshot()).fields
        await page.fill(_by_label(fields, "Country").id, "United States")
        return await tab.evaluate(
            "() => [document.getElementById('country-shown').textContent, "
            "document.getElementById('country-value').value,"
            " document.getElementById('country').value, window.__optionClicks.country]",
            isolated_context=False,
        )

    assert _run(scenario) == ["United States", "United States", "", 1]


def test_react_select_refill_same_value_is_noop() -> None:
    """S33-03"""

    async def scenario(tab: Any, page: ChromePage) -> Any:
        fields = (await page.snapshot()).fields
        field_id = _by_label(fields, "Country").id
        await page.fill(field_id, "United States")
        await page.fill(field_id, "United States")
        return await tab.evaluate(
            "() => [document.getElementById('country-shown').textContent, window.__optionClicks.country]",
            isolated_context=False,
        )

    assert _run(scenario) == ["United States", 1]


def test_combobox_uncommitted_click_raises_option_not_selected() -> None:
    """S33-03"""

    async def scenario(tab: Any, page: ChromePage) -> tuple[Any, ...]:
        fields = (await page.snapshot()).fields
        with pytest.raises(PageError) as info:
            await page.fill(_by_label(fields, "Uncommitted dropdown").id, "Alpha")
        state = await tab.evaluate(
            "() => [document.getElementById('uncommitted').value, document.getElementById('uncommitted-value').value,"
            " window.__optionClicks.uncommitted]",
            isolated_context=False,
        )
        return info.value, state

    err, state = _run(scenario)
    assert (err.code, err.step) == ("option_not_selected", "fill")
    assert "Alpha" not in str(err) and err.__cause__ is None and err.__context__ is None
    assert state == ["", "", 2]


def test_combobox_unknown_option_raises_option_not_found() -> None:
    """S33-03"""

    async def scenario(tab: Any, page: ChromePage) -> tuple[Any, ...]:
        fields = (await page.snapshot()).fields
        with pytest.raises(PageError) as info:
            await page.fill(_by_label(fields, "Country").id, "Atlantis")
        state = await tab.evaluate(
            "() => [document.getElementById('country').getAttribute('aria-expanded'),"
            " document.getElementById('country').value, document.getElementById('country-value').value]",
            isolated_context=False,
        )
        return info.value, state

    err, state = _run(scenario)
    assert (err.code, err.step) == ("option_not_found", "fill")
    assert "Atlantis" not in str(err) and "Atlantis" not in repr(err.args)
    assert state == ["false", "", ""]


def test_combobox_without_listbox_degrades_to_text() -> None:
    """S33-03"""

    async def scenario(tab: Any, page: ChromePage) -> tuple[Any, float]:
        start = time.monotonic()
        fields = (await page.snapshot()).fields
        return _by_label(fields, "Stuck dropdown"), time.monotonic() - start

    field, elapsed = _run(scenario)
    assert (field.kind, field.options) == ("text", ())
    assert elapsed < (mod._PROBE_TIMEOUT_MS / 1000) + 6


def _row(seq: int, widget: str, visible: bool = True) -> dict[str, Any]:
    return {
        "id": f"f{seq}", "kind": "text", "label": f"L{seq}", "required": False, "options": [], "widget": widget,
        "visible": visible, "cached_options": None, "value": "", "error": False, "message": "",
    }  # fmt: skip


class _FakePage:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows, self.calls = rows, list[str]()

    async def evaluate(self, _: str) -> dict[str, Any]:
        return {"fields": self.rows, "markers": [], "frames": [], "buttons": [], "auth": False}

    def locator(self, sel: str) -> Any:
        self.calls.append(sel)
        raise AssertionError("no browser call expected")


def _probed(monkeypatch: pytest.MonkeyPatch, page: ChromePage) -> list[str]:
    calls = list[str]()

    async def probe(self: ChromePage, field_id: str) -> tuple[str, ...]:
        calls.append(field_id)
        return ("A", "B")

    monkeypatch.setattr(ChromePage, "_probe_options", probe)
    return calls


def test_probe_budget_exhausted_leaves_remaining_comboboxes_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """S33-03"""
    rows = [_row(i, "combobox") for i in range(1, 5)]
    page = ChromePage(_FakePage(rows))  # type: ignore[arg-type]
    calls = _probed(monkeypatch, page)
    monkeypatch.setattr(mod, "_MAX_PROBES", 2)
    fields = asyncio.run(page.snapshot()).fields
    assert [(f.kind, f.options) for f in fields] == [("select", ("A", "B"))] * 2 + [("text", ())] * 2
    assert calls == ["f1", "f2"]

    calls.clear()
    monkeypatch.setattr(mod, "_MAX_PROBES", 30)
    monkeypatch.setattr(mod, "_PROBE_BUDGET_MS", 0)
    fields = asyncio.run(page.snapshot()).fields
    assert [f.kind for f in fields] == ["text"] * 4 and calls == []


def test_native_only_snapshot_makes_no_probe_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """S33-04"""
    hidden = _row(3, "combobox", visible=False)
    cached = {**_row(4, "combobox"), "cached_options": ["X", "Y"]}
    fake = _FakePage([_row(1, "native"), _row(2, "native"), hidden, cached])
    page = ChromePage(fake)  # type: ignore[arg-type]
    calls = _probed(monkeypatch, page)
    fields = asyncio.run(page.snapshot()).fields
    assert calls == [] and all("cookie" in selector for selector in fake.calls)
    assert [f.kind for f in fields] == ["text", "text", "text", "select"]
    assert fields[3].options == ("X", "Y")
