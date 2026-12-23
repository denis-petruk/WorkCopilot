"""A geocoded "Location (City)" box: its suggestions arrive late, or never, and only the right place is chosen."""

from __future__ import annotations

from typing import Any

import pytest

from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser.chrome_page import ChromePage
from tests.infrastructure.browser.test_chrome_page_greenhouse import _run

_PLACE = "Toronto, ON, Canada"
_OTHERS = ["Toronto, Ohio, United States", "Toronto, Kansas, United States"]


def _box(places: list[str], delay_ms: int) -> str:
    """Like the live geocoder: it suggests for a city name, and nothing for "city, region, country"."""
    return f"""<label id="L" for="city">Location (City)</label>
<div class="select"><div class="value"><span class="select__single-value" id="shown"></span>
<input id="city" role="combobox" aria-autocomplete="list" aria-controls="lb" aria-expanded="false"
 aria-labelledby="L" autocomplete="off"></div></div><ul id="lb" role="listbox"></ul>
<script>
const places = {places!r}, input = document.getElementById('city'), box = document.getElementById('lb');
let timer = 0;
input.addEventListener('input', () => {{
  clearTimeout(timer); box.replaceChildren();
  const typed = input.value.trim().toLowerCase();
  if (!typed || typed.includes(',') || {delay_ms} < 0) return;
  timer = setTimeout(() => {{
    for (const name of places.filter(p => p.toLowerCase().startsWith(typed))) {{
      const item = document.createElement('li');
      item.setAttribute('role', 'option'); item.textContent = name;
      item.onclick = () => {{ document.getElementById('shown').textContent = name; input.value = '';
        box.replaceChildren(); input.setAttribute('aria-expanded', 'false'); }};
      box.append(item);
    }}
    input.setAttribute('aria-expanded', 'true');
  }}, {delay_ms});
}});
</script>"""


def _fill(html: str) -> tuple[str, str, str]:
    """The place shown, the text left in the box and the value the snapshot reports, or the failure code."""

    async def scenario(tab: Any, page: ChromePage) -> tuple[str, str, str]:
        [field] = (await page.snapshot()).fields
        failure = ""
        try:
            await page.fill(field.id, _PLACE)
        except PageError as exc:
            failure = exc.code
        [field] = (await page.snapshot()).fields
        shown = await tab.evaluate("document.getElementById('shown').textContent")
        return shown, await tab.input_value("#city"), failure or field.value

    return _run(scenario, html)


def test_late_suggestions_are_waited_for_and_the_exact_place_is_chosen() -> None:
    places = [_OTHERS[0], "Toronto, Ontario, Canada", _OTHERS[1]]
    assert _fill(_box(places, 1500)) == ("Toronto, Ontario, Canada", "", _PLACE)


@pytest.mark.parametrize(("places", "delay"), [
    (_OTHERS, 100),  # the city exists, not in this region and country
    (["Toronto, Ontario, Canada", "Toronto, Ontario, Canada"], 100),  # two the same: the owner picks
    ([], -1),  # suggestions never arrive
])  # fmt: skip
def test_without_one_exact_match_the_box_is_left_empty_for_the_owner(places: list[str], delay: int) -> None:
    assert _fill(_box(places, delay)) == ("", "", "option_not_found")
