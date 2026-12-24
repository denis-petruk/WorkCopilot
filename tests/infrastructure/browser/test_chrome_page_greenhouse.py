"""ChromePage in a real, offline Chrome (skipped if absent): fields, safety stops, destinations and the web page."""

from __future__ import annotations

import asyncio
import base64
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest

from job_automation.forms.domain.fill import still_empty
from job_automation.forms.domain.page import FormField, detect_challenge
from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser.chrome_page import ChromePage
from tests.support.forms_rig import _Rig
from tests.support.import_scan import SOURCE
from tests.support.offline_chrome import OFFLINE_ARGS
from tests.support.sample_data import make_pair

_HTML = (Path(__file__).parents[2] / "fixtures" / "forms" / "greenhouse_form.html").read_text(encoding="utf-8")
T = TypeVar("T")
_EMBED = "https://job-boards.greenhouse.io/embed/job_app?for=example&token=42"
_ASSETS = SOURCE / "entrypoints" / "web_assets"


def _run(scenario: Callable[[Any, ChromePage], Awaitable[T]], html: str = _HTML) -> T:
    from patchright.async_api import Error  # noqa: PLC0415
    from patchright.async_api import async_playwright as start_runtime  # noqa: PLC0415

    async def go() -> T:
        async with start_runtime() as runtime:
            try:
                browser = await runtime.chromium.launch(channel="chrome", args=OFFLINE_ARGS)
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


def test_labels_follow_aria_labelledby_and_native_controls_are_filled() -> None:
    """S33-02, S33-04: ids resolve, several join in order, dangling ids fall back, and no field is left unnamed."""

    async def scenario(tab: Any, page: ChromePage) -> tuple[Any, ...]:
        fields = (await page.snapshot()).fields
        by = {f.label: f for f in fields}
        assert {"First name", "Why us? (max 100 words)", "Email"} <= set(by) and all(by)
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

    async def scenario(tab: Any, page: ChromePage) -> None:
        left = await rig.service.fill(
            page, rig.job, make_pair(), rig.candidate, resume=str(resume), letter=str(letter)
        )
        final = await page.snapshot()
        assert left == ()
        assert _by_label(final.fields, "First name").value == "Mina"
        assert _by_label(final.fields, "Email").value == "mina@example.test"
        assert _by_label(final.fields, "Resume").value == resume.name
        assert _by_label(final.fields, "Cover Letter").value == letter.name
        assert await tab.evaluate("() => [window.nextEvents, window.submitEvents]", isolated_context=False) == [0, 0]

    _run(scenario, html)


_APPLICATION = '<label for="fn">First name</label><input id="fn">'


@pytest.mark.parametrize(
    ("html", "sign_in"),
    [
        (_APPLICATION + "<button>Submit application</button>", False),
        (_APPLICATION + '<input type="password" style="display:none"><button>Submit application</button>', False),
        (_APPLICATION + '<label for="z">Postal/Zip Code*</label><input id="z">', False),
        ('<input type="email"><input type="password"><button>Go</button>', True),
        ('<p>Enter the code</p><input autocomplete="one-time-code">', True),
    ],
)
def test_a_sign_in_page_is_recognised(html: str, sign_in: bool) -> None:
    async def scenario(tab: Any, page: ChromePage) -> None:
        assert (await page.snapshot()).auth is sign_in

    _run(scenario, html)


def test_nothing_is_clicked_while_a_challenge_shows() -> None:
    html = """
    <div id="captcha-challenge">Human verification</div>
    <div id="cookie-banner"><button type="button" onclick="window.clicks++">Accept all</button></div>
    <input role="combobox" onclick="window.clicks++">
    <button type="button" onclick="window.clicks++">Next</button>
    <script>window.clicks = 0;</script>
    """

    async def scenario(tab: Any, page: ChromePage) -> None:
        snapshot = await page.snapshot()
        assert detect_challenge(snapshot) and len(snapshot.fields) == 1
        assert await tab.evaluate("() => window.clicks", isolated_context=False) == 0

    _run(scenario, html)


def test_options_read_before_a_challenge_appears_are_kept() -> None:
    html = """
    <label id="L" for="zone">Time zone</label>
    <input id="zone" role="combobox" aria-labelledby="L" aria-controls="lb" onclick="window.clicks++; lb.hidden=false">
    <div id="lb" hidden><div role="option">Eastern Time</div><div role="option">Pacific Time</div></div>
    <script>window.clicks = 0;</script>
    """

    async def scenario(tab: Any, page: ChromePage) -> None:
        for _ in range(2):
            snapshot = await page.snapshot()
            (field,) = snapshot.fields
            assert (field.kind, field.options) == ("select", ("Eastern Time", "Pacific Time"))
            await tab.evaluate("() => document.body.insertAdjacentHTML('beforeend', '<div class=cf-turnstile>?</div>')",
                               isolated_context=False)
        assert detect_challenge(snapshot) and await tab.evaluate("() => window.clicks", isolated_context=False) == 1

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


def test_the_old_greenhouse_address_may_lead_to_the_new_one_for_the_same_posting() -> None:
    old, new = "https://boards.greenhouse.io/test-board/jobs/123", "https://job-boards.greenhouse.io/test-board/jobs/"

    async def scenario(tab: Any, _: ChromePage) -> None:
        for number in ("123", "456"):
            await tab.route(new + number, lambda route: route.fulfill(body="<input id='em'>", content_type="text/html"))
        page = ChromePage(tab, expected_greenhouse_url=old)
        await tab.goto(new + "123")
        assert len((await page.snapshot()).fields) == 1
        await tab.goto(new + "456")
        with pytest.raises(PageError, match="unexpected_destination"):
            await page.snapshot()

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


def test_greenhouse_invisible_recaptcha_badge_is_not_a_challenge() -> None:
    """Every Greenhouse form loads an invisible reCAPTCHA anchor and badge; only its visible bframe needs a human."""
    anchor = "https://www.recaptcha.net/recaptcha/enterprise/anchor?k=SITEKEY&co=ORIGIN&size=invisible"
    html = f"""
    <form><label for="first">First Name</label><input id="first" required></form>
    <div class="grecaptcha-badge" style="width:256px;height:60px">
      <div class="grecaptcha-logo"><iframe title="reCAPTCHA" src="{anchor}" width="256" height="60"></iframe></div>
    </div>
    """

    async def scenario(tab: Any, page: ChromePage) -> None:
        assert not detect_challenge(await page.snapshot())
        await tab.evaluate(
            """() => { const f = document.createElement('iframe');
              f.src = 'https://www.recaptcha.net/recaptcha/enterprise/bframe?k=SITEKEY';
              document.body.appendChild(f); }""",
            isolated_context=False,
        )
        assert detect_challenge(await page.snapshot())

    _run(scenario, html)


_COMPACT_SELECT = """
<label id="L-dial">Country</label>
<div class="select"><div class="select__value-container"><div class="select__single-value" id="dial-shown"></div>
<div class="select__input-container"><input id="dial" role="combobox" aria-labelledby="L-dial" autocomplete="off"></div>
</div></div>
<label id="L-prev">Worked here before?</label>
<div class="select"><div class="select__value-container"><div class="select__single-value" id="prev-shown"></div>
<div class="select__input-container"><input id="prev" role="combobox" aria-labelledby="L-prev" autocomplete="off"></div>
</div></div>
<script>
  function combo(id, options, show) {
    const input = document.getElementById(id), shown = document.getElementById(id + "-shown");
    const box = input.parentElement;
    function close() { input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-controls");
      const old = document.getElementById("lb-" + id); if (old) old.remove(); }
    function open(filter) {
      close(); input.setAttribute("aria-expanded", "true"); input.setAttribute("aria-controls", "lb-" + id);
      const lb = document.createElement("div"); lb.id = "lb-" + id; lb.setAttribute("role", "listbox");
      options.filter(o => o.toLowerCase().includes((filter || "").toLowerCase())).forEach(text => {
        const opt = document.createElement("div"); opt.setAttribute("role", "option"); opt.textContent = text;
        opt.addEventListener("click", () => { input.value = ""; shown.innerHTML = show(text); close(); });
        lb.appendChild(opt); });
      box.appendChild(lb); }
    input.addEventListener("click", () => open(""));
    input.addEventListener("input", () => open(input.value));
  }
  combo("dial", ["United States +1", "Canada +1", "Albania +355"],
        t => '<div class="iti__flag"></div><span>' + t.split(" ").pop() + '</span>');
  combo("prev", ["No", "No, never", "No never"], t => "No");
</script>
"""


def test_compact_dial_code_display_counts_as_the_chosen_option() -> None:
    """Greenhouse's phone country select shows only "+1" after "Canada +1" is chosen; that is a committed choice.

    A display that equals another option's full text is still ambiguous and stays ``option_not_selected``.
    """

    async def scenario(tab: Any, page: ChromePage) -> None:
        fields = {f.label: f.id for f in (await page.snapshot()).fields}
        await page.fill(fields["Country"], "Canada")
        shown = await tab.evaluate("() => document.getElementById('dial-shown').innerText", isolated_context=False)
        assert shown == "+1"
        with pytest.raises(PageError) as error:
            await page.fill(fields["Worked here before?"], "No, never")
        assert error.value.code == "option_not_selected"
        with pytest.raises(PageError) as error:  # typing filters "No" out of the list; a wordy part still fails
            await page.fill(fields["Worked here before?"], "No never")
        assert error.value.code == "option_not_selected"

    _run(scenario, _COMPACT_SELECT)


def test_snapshot_reads_a_picked_dropdown_back_as_the_chosen_option() -> None:
    """React-Select clears its input after a pick, so the snapshot reads the committed display, not ``input.value``.

    Live run on ``95eda94``: every required Greenhouse dropdown read back "" and the posting was skipped with
    "value did not stay after filling". A compact display ("+1" for "Canada +1") reads back as the pick; a display
    the page cleared or changed afterwards reads back as what it now shows.
    """

    async def scenario(tab: Any, page: ChromePage) -> None:
        ids = {f.label: f.id for f in (await page.snapshot()).fields}
        dial, prev = ids["Country"], ids["Worked here before?"]
        await page.fill(dial, "Canada +1")
        await page.fill(prev, "No")
        snap = await page.snapshot()
        values = {f.id: f.value for f in snap.fields}
        assert values[dial] == "Canada +1"
        assert values[prev] == "No"
        assert still_empty(snap.fields, {dial: "Canada +1", prev: "No"}) == ()
        await tab.evaluate("() => { document.getElementById('dial-shown').innerHTML = ''; }", isolated_context=False)
        await tab.evaluate(
            "() => { document.getElementById('prev-shown').textContent = 'No, never'; }", isolated_context=False
        )
        values = {f.id: f.value for f in (await page.snapshot()).fields}
        assert values[dial] == ""
        assert values[prev] == "No, never"

    _run(scenario, _COMPACT_SELECT)


_UPLOAD_GROUPS = """
<div class="field-wrapper"><div class="file-upload" role="group" aria-labelledby="upload-label-resume">
  <div class="label" id="upload-label-resume">Resume/CV<span>*</span></div>
  <div class="file-upload__wrapper"><div class="button-container"><div class="secondary-button">
    <div><label for="resume">Attach</label><input id="resume" type="file" class="visually-hidden"></div>
  </div></div></div>
</div></div>
<div class="field-wrapper"><div class="file-upload" role="group" aria-labelledby="upload-label-cover_letter">
  <div class="label" id="upload-label-cover_letter">Cover Letter</div>
  <div class="file-upload__wrapper"><div class="button-container"><div class="secondary-button">
    <div><label for="cover_letter">Attach</label><input id="cover_letter" type="file" class="visually-hidden"></div>
  </div></div></div>
</div></div>
"""


def test_upload_input_takes_its_group_name_not_the_attach_button() -> None:
    """Greenhouse labels each hidden file input "Attach"; the field's name is on its ``role=group`` wrapper."""

    async def scenario(tab: Any, page: ChromePage) -> None:
        files = [f.label for f in (await page.snapshot()).fields if f.kind == "file"]
        assert files == ["Resume/CV*", "Cover Letter"]

    _run(scenario, _UPLOAD_GROUPS)


def test_radio_group_legend_is_part_of_each_option_label() -> None:
    html = (
        "<form><fieldset><legend>Are you a protected veteran?</legend>"
        "<input type='radio' id='r1' name='vet' value='1' required><label for='r1'>Yes</label>"
        "<input type='radio' id='r2' name='vet' value='0'><label for='r2'>No</label></fieldset></form>"
    )

    async def scenario(tab: Any, page: ChromePage) -> tuple[FormField, ...]:
        return (await page.snapshot()).fields

    fields = _run(scenario, html)
    assert [(f.label, f.group) for f in fields] == [
        ("Are you a protected veteran? — Yes", "vet"),
        ("Are you a protected veteran? — No", "vet"),
    ]


def test_boxes_that_share_a_name_are_one_question_and_other_boxes_are_not() -> None:
    html = (
        "<form><fieldset><legend>Which countries?</legend>"
        "<input type='checkbox' id='a' name='c[]' required><label for='a'>Australia</label>"
        "<input type='checkbox' id='b' name='c[]' required><label for='b'>Canada</label></fieldset>"
        "<fieldset><legend>Promises</legend><input type='checkbox' id='t' name='terms' required>"
        "<label for='t'>Terms</label></fieldset></form>"
    )

    async def scenario(tab: Any, page: ChromePage) -> tuple[FormField, ...]:
        first = (await page.snapshot()).fields
        await page.fill(first[1].id, "true")
        return (await page.snapshot()).fields

    fields = _run(scenario, html)
    assert [(f.label, f.group, f.value) for f in fields] == [
        ("Which countries? — Australia", "c[]", "false"), ("Which countries? — Canada", "c[]", "true"),
        ("Terms", "", "false"),
    ]


def test_a_list_with_one_box_is_still_one_question() -> None:
    html = (
        "<form><fieldset><legend>Applicant Privacy Policy *</legend>"
        "<input type='checkbox' id='p' name='q1[]' required><label for='p'>Acknowledge/Confirm</label></fieldset>"
        "</form>"
    )

    async def scenario(tab: Any, page: ChromePage) -> tuple[FormField, ...]:
        first = (await page.snapshot()).fields
        await page.fill(first[0].id, "true")
        return (await page.snapshot()).fields

    (box,) = _run(scenario, html)
    assert (box.label, box.group, box.value) == ("Applicant Privacy Policy * — Acknowledge/Confirm", "q1[]", "true")


def _open_embed(landed: str) -> None:
    """Snapshot the fixture served at ``landed`` by a page that expects the embed form; nothing leaves the machine."""

    async def scenario(tab: Any, _: ChromePage) -> None:
        await tab.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html", body=_HTML))
        page = ChromePage(tab, expected_greenhouse_url=_EMBED)
        await tab.goto(landed)
        assert (await page.snapshot()).fields

    _run(scenario)


@pytest.mark.parametrize("landed", [_EMBED, _EMBED + "&gh_src=abc"])
def test_embed_form_of_the_same_posting_is_accepted(landed: str) -> None:
    _open_embed(landed)


@pytest.mark.parametrize(
    "landed",
    [
        "https://job-boards.greenhouse.io/embed/job_app?for=example&token=43",
        "https://job-boards.greenhouse.io/embed/job_app?for=other&token=42",
        "https://job-boards.greenhouse.io/embed/job_app?for=example",
        "https://job-boards.greenhouse.io/embed/job_board?for=example&token=42",
        "https://example.test/embed/job_app?for=example&token=42",
    ],
)
def test_another_posting_board_or_host_is_refused(landed: str) -> None:
    with pytest.raises(PageError, match="unexpected_destination"):
        _open_embed(landed)


_EMAIL = "jordan.quillfeather@example.test"


def test_a_full_email_address_is_visible_on_the_check_screen() -> None:
    page_html = (_ASSETS / "index.html").read_text(encoding="utf-8").split("<script")[0]
    font = "data:font/woff2;base64," + base64.b64encode((_ASSETS / "im-fell.woff2").read_bytes()).decode()
    css = (_ASSETS / "app.css").read_text(encoding="utf-8").replace("/im-fell.woff2", font)
    style = f"<style>{css}</style>"  # the app's own font: a fallback font has other widths on each system

    async def scenario(tab: Any, _: ChromePage) -> int:
        await tab.set_viewport_size({"width": 1280, "height": 900})
        await tab.evaluate("document.fonts.load('21px \"IM FELL English\"')")
        return int(await tab.evaluate(
            """(email) => {
              document.getElementById('check-form').closest('section').hidden = false;
              const fields = ['First name', 'Last name', 'Email', 'Phone number'].map((name) => {
                const label = document.createElement('label'), input = document.createElement('input');
                input.value = name === 'Email' ? email : 'x';
                label.append(name, input);
                return label;
              });
              document.getElementById('contacts').replaceChildren(...fields);
              const box = fields[2].querySelector('input');
              return box.scrollWidth - box.clientWidth;
            }""",
            _EMAIL,
        ))  # fmt: skip

    assert _run(scenario, page_html.replace("</head>", style + "</head>")) <= 0


def test_the_key_box_is_never_a_password_field() -> None:
    """Chrome offers to save whatever was typed into a field that was ever a password field."""
    page = (_ASSETS / "index.html").read_text(encoding="utf-8")
    box = page[page.index('<input id="key"') :].split(">", 1)[0]
    assert 'type="text"' in box and 'class="secret"' in box


def test_a_test_browser_cannot_reach_an_outside_host() -> None:
    from patchright.async_api import Error  # noqa: PLC0415
    from patchright.async_api import async_playwright as start_runtime  # noqa: PLC0415

    async def go() -> None:
        async with start_runtime() as runtime:
            browser = await runtime.chromium.launch(channel="chrome", args=OFFLINE_ARGS)
            try:
                with pytest.raises(Error, match="ERR_NAME_NOT_RESOLVED"):
                    await (await browser.new_page()).goto("https://www.recaptcha.net/")
            finally:
                await browser.close()

    asyncio.run(go())


def test_every_test_browser_is_launched_offline() -> None:
    launches = [
        (path.name, line)
        for path in Path(__file__).parents[2].rglob("test_*.py")
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(r"runtime\.chromium\.launch\(", line)
    ]
    assert launches and [name for name, line in launches if "args=OFFLINE_ARGS" not in line] == []


@pytest.mark.parametrize(("buttons", "error"), [
    ("<button>Attach</button><button type=submit>Submit application</button>", ""),
    ("<button type=submit>Submit application</button><button type=submit>Submit</button>", "field_ambiguous"),
    ("<button type=submit>Submit and create an account</button>", "field_missing"),
    ("<button type=submit hidden>Submit</button>", "field_missing"),
])  # fmt: skip
def test_auto_submit_clicks_the_one_submit_button_or_nothing(buttons: str, error: str) -> None:
    html = f"<form onsubmit=\"document.body.append('Thank you for applying'); return false\">{buttons}</form>"

    async def scenario(tab: Any, page: ChromePage) -> tuple[str, bool]:
        await page.arm_confirmation()
        try:
            await page.submit()
        except PageError as exc:
            return exc.code, await page.submitted()
        return "", await page.submitted()

    assert _run(scenario, html) == (error, not error)
