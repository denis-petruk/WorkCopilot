"""``run`` continues from the tailored files into the form stage; nothing is submitted without a typed yes."""

from __future__ import annotations

import asyncio
import json
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import pytest
from patchright.async_api import Error as BrowserError

from job_automation.entrypoints import _job_search, app
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.application.service import ApplyResult, FormError
from job_automation.forms.domain.page import FormField, PageSnapshot
from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser import chrome_page as chrome_page_mod
from job_automation.infrastructure.browser.chrome_page import ChromePage
from job_automation.jobs.application.pipeline import PipelinePorts, RunReport, run_pipeline
from job_automation.tailoring.application.service import Delivery
from job_automation.tailoring.domain.documents import Document, DocumentPair
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _sync
from tests.support.html_page import HtmlPage
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.sample_data import make_pair

SETTINGS = AppSettings(app_data_root=Path(tempfile.gettempdir()).resolve() / "app-data-for-form-stage-tests")


def _documents(status: Literal["handed_off", "revision_limit"] = "handed_off") -> Any:
    async def deliver(items: Any, review: Any, handoff: Any) -> list[Delivery]:
        job_id = items[0][0].job_id
        resume = Document(kind="resume", revision=1, text="# Pat Doe\n## Summary\nSynthetic.", flags=())
        letter = Document(kind="letter", revision=1, text="Synthetic letter.", flags=())
        return [Delivery(DocumentPair(job_id=job_id, resume=resume, letter=letter), status)]

    return SimpleNamespace(service=SimpleNamespace(deliver=deliver))


class _Opened:
    def __init__(self, page: Any, log: list[dict[str, Any]], *, fail: Exception | None = None) -> None:
        self.page, self.log, self.fail = page, log, fail

    def __call__(self, settings: AppSettings, job: Any, text: str, **extra: Any) -> _Opened:
        self.log.append(extra)
        return self

    async def __aenter__(self) -> tuple[Any, str]:
        if self.fail is not None:
            raise self.fail
        return self.page, str(self.log[-1].get("resume_pdf", ""))

    async def __aexit__(self, *exc: object) -> None:
        self.log.append({"closed": True})


def _run(fakes: _Fakes, forms: Any, opened: Any, documents: Any = None) -> RunReport:
    base = fakes.ports()
    form = _job_search._pipeline_form(
        SETTINGS, base, forms=forms, documents=documents or _documents(), open_page=opened
    )
    return asyncio.run(run_pipeline(replace(base, form=form), max_requests=3, backoff=0.0))


def test_run_hands_tailored_posting_to_form_stage() -> None:  # E2E-01
    fakes, calls, log = _Fakes([posting("good")]), [], []  # type: ignore[var-annotated]

    async def apply(job: Any, pair: Any, page: Any, path: str, letter: str | None = None) -> ApplyResult:
        calls.append((path, letter))
        return ApplyResult("applied")

    forms = SimpleNamespace(service=SimpleNamespace(apply=apply))
    report = _run(fakes, forms, _Opened(object(), log))
    key = report.postings[0].key
    folder = SETTINGS.app_data_root / "output" / "run-1" / key
    assert calls == [(str(folder / "resume.pdf"), str(folder / "letter.pdf"))]
    assert (report.stopped, report.form_status) == ("after_form", "applied")
    assert {n for k, n in fakes.files if k == key} >= {"resume.pdf", "letter.pdf", "resume.txt", "letter.txt"}
    assert fakes.recorded[-1][1:] == ("tailored", None) and log[-1] == {"closed": True}


@pytest.mark.parametrize("status", ["unconfirmed", "skipped", "blocked", "revision_limit"])
def test_other_statuses_are_parked_with_the_raw_status(status: str) -> None:
    fakes = _Fakes([posting("good")])

    async def apply(*args: Any, **kwargs: Any) -> ApplyResult:
        return ApplyResult(status, ("ACCOUNT_REQUIRED",))  # type: ignore[arg-type]

    documents = _documents("revision_limit") if status == "revision_limit" else None
    forms = SimpleNamespace(service=SimpleNamespace(apply=apply))
    report = _run(fakes, forms, _Opened(object(), []), documents)
    expected = status if status == "revision_limit" else f"{status}:ACCOUNT_REQUIRED"
    assert report.form_status == "parked" and report.form_reasons[0] == expected


@pytest.mark.parametrize("answer", ["c", None])
def test_run_never_submits_without_yes(
    answer: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:  # E2E-01
    rig = _Rig(tmp_path)
    rig.service.review = _job_search._terminal_final_review
    page = HtmlPage([_form(*_KNOWN, final=True)])

    typed = iter([] if answer is None else [answer])  # after the typed answer, input ends (EOF)

    def read(prompt: str = "") -> str:
        try:
            return next(typed)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", read)
    fakes = _Fakes([posting("good")])
    forms = SimpleNamespace(service=rig.service)
    report = _run(fakes, forms, _Opened(page, []))
    assert page.clicks == 0 and report.form_status == "cancelled" and fakes.recorded == []
    assert not rig.repo.attempt(rig.job.job_id)


def test_form_browser_error_stops_unrecorded_and_closes() -> None:  # E2E-02
    fakes, log = _Fakes([posting("good")]), []  # type: ignore[var-annotated]

    async def apply(*args: Any, **kwargs: Any) -> ApplyResult:
        raise BrowserError("Target closed")

    forms = SimpleNamespace(service=SimpleNamespace(apply=apply))
    report = _run(fakes, forms, _Opened(object(), log))
    assert (report.stopped, report.last_step, fakes.recorded) == ("error", "form", [])
    assert "FormError: form:browser:Error" in report.error and "Target closed" not in report.error
    assert log[-1] == {"closed": True}
    failing = _Opened(object(), [], fail=BrowserError("launch"))
    again = _run(_Fakes([posting("good")]), forms, failing)
    assert again.stopped == "error" and "form:browser:Error" in again.error and "launch" not in again.error


@_sync
async def test_letter_goes_to_the_cover_letter_field(tmp_path: Path) -> None:  # E2E-01
    rig = _Rig(tmp_path)
    files = _field("cv", "Résumé / CV", typ="file") + _field("cl", "Cover letter", typ="file")
    page = HtmlPage([_form(files, *_KNOWN, final=True)])
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "/x/resume.pdf", "/x/letter.pdf")
    assert result.status == "applied"
    assert (page.values["cv"], page.values["cl"]) == ("resume.pdf", "letter.pdf")
    reversed_files = _field("cl", "Cover letter", typ="file") + _field("cv", "Resume", typ="file")
    other = HtmlPage([_form(reversed_files, *_KNOWN, final=True)])
    await rig.service.apply(rig.job, make_pair("job-0"), other, "/x/resume.pdf", "/x/letter.pdf")
    assert (other.values["cv"], other.values["cl"]) == ("resume.pdf", "letter.pdf")
    old = HtmlPage([_form(files, *_KNOWN, final=True)])
    await rig.service.apply(rig.job, make_pair("job-0"), old, "/x/resume.pdf")
    assert (old.values["cv"], "cl" in old.values) == ("resume.pdf", False)


def test_no_form_flag_stops_after_tailoring(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, *, title: str, location: str) -> Any:
        return _Fakes([posting("good")]).ports()

    async def run(ports: PipelinePorts, **limits: float) -> RunReport:
        seen["form"] = ports.form
        return RunReport.model_validate(
            {"run_id": "run-1", "last_step": "tailored", "stopped": "after_tailoring", "next_step": "n"}
        )

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    monkeypatch.setattr(_job_search, "run_pipeline", run)
    monkeypatch.setattr(_job_search, "AppSettings", lambda: SETTINGS)
    assert app.main(["run", "--no-form", "--title", "Dev", "--location", "CA"]) == 0
    assert seen["form"] is None
    assert json.loads(capsys.readouterr().out)["stopped"] == "after_tailoring"


def test_run_builds_the_form_stage_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(_job_search, "build_pipeline_ports", lambda s, *, title, location: _Fakes([]).ports())
    stage = (SimpleNamespace(service=None), SimpleNamespace(service=None))
    monkeypatch.setattr(_job_search, "build_run_form_stage", lambda settings, *, pause, review, pronouns=None: stage)

    async def run(ports: PipelinePorts, **limits: float) -> RunReport:
        seen["form"] = ports.form
        return RunReport.model_validate(
            {"run_id": "run-1", "last_step": "form", "stopped": "after_form", "next_step": "n"}
        )

    monkeypatch.setattr(_job_search, "run_pipeline", run)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app"))
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "synthetic-form")  # scope 3: preflight needs a form model
    assert app.main(["run", "--title", "Dev", "--location", "CA"]) == 0  # after_form is a normal end
    assert callable(seen["form"])


def test_patchright_snapshot_retries_after_navigation_redirect() -> None:
    calls: list[str] = []

    class _RedirectingPage:
        async def evaluate(self, script: str) -> dict[str, Any]:
            calls.append("evaluate")
            if len(calls) == 1:
                raise BrowserError(
                    "Page.evaluate: Execution context was destroyed, most likely because of a navigation"
                )
            return {"fields": [], "markers": [], "frames": [], "buttons": ["Submit"], "auth": False}

        async def wait_for_load_state(self, state: str, *, timeout: int = 5_000) -> None:
            calls.append(f"wait:{state}")

    snap = asyncio.run(ChromePage(_RedirectingPage()).snapshot())  # type: ignore[arg-type]
    assert snap.final is True and calls == ["evaluate", "wait:load", "evaluate"]


@_sync
async def test_fill_page_fills_newly_mounted_known_field(tmp_path: Path) -> None:  # PR-05
    rig = _Rig(tmp_path)
    first = PageSnapshot(fields=(FormField(id="f0", label="First name", kind="text", required=True),), final=True)
    second = PageSnapshot(
        fields=(
            FormField(id="f0", label="First name", kind="text", required=True, value="Pat"),
            FormField(id="f1", label="Email address\u00a0*", kind="text", required=True, value=""),
        ),
        final=True,
    )
    filled: dict[str, str] = {}

    class _DynamicPage:
        def __init__(self) -> None:
            self.snaps = 0

        async def snapshot(self) -> PageSnapshot:
            self.snaps += 1
            if self.snaps == 1:
                return first
            if self.snaps == 2:
                return second
            return PageSnapshot(
                fields=(
                    FormField(id="f0", label="First name", kind="text", required=True, value=filled.get("f0", "")),
                    FormField(
                        id="f1",
                        label="Email address\u00a0*",
                        kind="text",
                        required=True,
                        value=filled.get("f1", ""),
                    ),
                ),
                final=True,
            )

        async def fill(self, field_id: str, value: str) -> None:
            filled[field_id] = value

    route = await rig.service.fill_page(rig.job, _DynamicPage())  # type: ignore[arg-type]
    assert route.route == "continue" and filled["f1"] == rig.candidate.personal_info.email


def _browser_error_text(message: str) -> str:
    async def apply(*args: Any, **kwargs: Any) -> ApplyResult:
        raise BrowserError(message)

    forms = SimpleNamespace(service=SimpleNamespace(apply=apply))
    report = _run(_Fakes([posting("good")]), forms, _Opened(object(), []))
    assert report.stopped == "error"
    return report.error


def test_form_browser_error_appends_sanitized_first_line() -> None:  # CR1-4: value change, now code only
    text = _browser_error_text("goto https://x.test/a?id=1#top failed\nCall log:")
    assert "FormError: form:browser:Error" in text
    assert "goto" not in text and "Call log" not in text and "id=1" not in text


def test_form_browser_error_suffix_capped_at_160() -> None:  # CR1-4: value change, no vendor suffix at all
    text = _browser_error_text("x" * 500)
    assert "FormError: form:browser:Error" in text
    assert "xxx" not in text and len(text) < 160
    assert "token" not in _browser_error_text("open https://u:token@x.test/p now")


def test_patchright_snapshot_unreachable_after_retries_exhausted() -> None:  # PR-05
    calls: list[str] = []

    class _Page:
        async def evaluate(self, script: str) -> dict[str, Any]:
            calls.append("evaluate")
            raise BrowserError("Execution context was destroyed")

        async def wait_for_load_state(self, state: str, *, timeout: int = 5_000) -> None:
            calls.append("wait")

    with pytest.raises(PageError, match="browser_error:snapshot"):  # scope 1: PageError, no vendor text
        asyncio.run(ChromePage(_Page()).snapshot())  # type: ignore[arg-type]
    assert calls.count("evaluate") == 4 and calls.count("wait") == 3


def test_patchright_snapshot_non_transient_error_not_retried() -> None:
    calls: list[str] = []

    class _Page:
        async def evaluate(self, script: str) -> dict[str, Any]:
            calls.append("evaluate")
            raise BrowserError("Target closed")

    with pytest.raises(PageError, match="target_closed:snapshot"):  # scope 1: PageError, no vendor text
        asyncio.run(ChromePage(_Page()).snapshot())  # type: ignore[arg-type]
    assert calls == ["evaluate"]


@_sync
async def test_form_skips_refill_when_value_already_matches(tmp_path: Path) -> None:  # PR-05
    rig = _Rig(tmp_path)
    info = rig.candidate.personal_info
    f0 = FormField(id="f0", label="First name", kind="text", required=True, value=info.first_name or "")
    late = FormField(id="f1", label="Email address", kind="text", required=True, value=info.email or "")
    filled: list[str] = []

    class _Page:
        snaps = 0

        async def snapshot(self) -> PageSnapshot:
            self.snaps += 1
            return PageSnapshot(fields=(f0,) if self.snaps == 1 else (f0, late), final=True)

        async def fill(self, field_id: str, value: str) -> None:
            filled.append(field_id)

    page = _Page()
    await rig.service.fill_page(rig.job, page)  # type: ignore[arg-type]
    assert page.snaps == 2 and filled == []


def test_form_browser_error_has_no_cause_or_context(monkeypatch: pytest.MonkeyPatch) -> None:  # CR1-4
    import traceback

    seen: dict[str, Any] = {}

    def fake_stage(**kwargs: Any) -> Any:
        seen.update(kwargs)

    monkeypatch.setattr(_job_search, "form_stage", fake_stage)
    forms = SimpleNamespace(service=SimpleNamespace())
    base = _Fakes([posting("good")]).ports()
    _job_search._pipeline_form(
        SETTINGS, base, forms=forms, documents=_documents(),  # type: ignore[arg-type]
        open_page=_Opened(object(), [], fail=BrowserError("secret-vendor-text")),
    )
    job = SimpleNamespace(job_id="j")
    pair = SimpleNamespace(resume=SimpleNamespace(text="t"))
    monkeypatch.setattr(_job_search, "document_files", lambda *a, **k: {})

    async def go() -> None:
        async with seen["open_page"](job, "k", pair):
            pass

    with pytest.raises(FormError) as info:
        asyncio.run(go())
    rendered = str(info.value) + "".join(traceback.format_exception(info.value))
    assert "secret-vendor-text" not in rendered
    assert info.value.__cause__ is None and info.value.__context__ is None


@dataclass
class _FakeNode:
    tag: str
    kind: str = "text"
    label: str = ""
    visible: bool = True
    auth_id: str | None = None
    value: str = ""


class _FakeChromeLocator:
    def __init__(self, page: _FakeChromePage, selector: str, *, role_name: Any = None) -> None:
        self._page = page
        self._selector = selector
        self._role_name = role_name

    def _matches(self) -> list[_FakeNode]:
        if self._role_name is not None:
            return [
                n
                for n in self._page.nodes
                if n.tag == "button" and self._role_name.search(n.label)
            ]
        sel = self._selector
        if sel.startswith('[data-ja-auth-id="') and sel.endswith('"]'):
            cid = sel[len('[data-ja-auth-id="') : -2]
            return [n for n in self._page.nodes if n.auth_id == cid]
        if "type=password" in sel:
            return [n for n in self._page.nodes if n.tag == "input" and n.kind == "password"]
        if "type=email" in sel:
            return [n for n in self._page.nodes if n.tag == "input" and n.kind == "email"]
        if "code" in sel or "token" in sel:
            return [n for n in self._page.nodes if n.tag == "input" and n.kind in ("code", "text")]
        return []

    @property
    def first(self) -> _FakeChromeLocator:
        return _FakeChromeLocatorFirst(self._page, self._selector, role_name=self._role_name)

    async def all(self) -> list[_FakeChromeLocator]:
        return [_FakeChromeNodeLocator(self._page, node) for node in self._matches()]

    async def count(self) -> int:
        return len(self._matches())


class _FakeChromeNodeLocator(_FakeChromeLocator):
    def __init__(self, page: _FakeChromePage, node: _FakeNode) -> None:
        super().__init__(page, "")
        self._node = node

    async def is_visible(self) -> bool:
        return self._node.visible

    async def fill(self, value: str) -> None:
        if self._node.kind == "password" and not self._node.visible:
            self._page.hidden_password_fills += 1
        self._node.value = value
        self._page.fills.append((self._node.auth_id or self._node.label, value))

    async def click(self) -> None:
        self._page.clicks.append(self._node.auth_id or self._node.label)
        if self._page.on_click is not None:
            self._page.on_click(self._node)


class _FakeChromeLocatorFirst(_FakeChromeLocator):
    async def _target(self) -> _FakeNode:
        matches = self._matches()
        if not matches:
            raise BrowserError("locator resolved to 0 elements")
        return matches[0]

    async def is_visible(self) -> bool:
        return (await self._target()).visible

    async def fill(self, value: str) -> None:
        node = await self._target()
        await _FakeChromeNodeLocator(self._page, node).fill(value)

    async def click(self) -> None:
        node = await self._target()
        await _FakeChromeNodeLocator(self._page, node).click()


class _FakeChromePage:
    def __init__(
        self,
        nodes: list[_FakeNode],
        *,
        eval_payload: dict[str, Any] | None = None,
        body_text: str = "",
        on_click: Any = None,
    ) -> None:
        self.nodes = nodes
        self.eval_payload = eval_payload or {"fields": [], "markers": [], "frames": [], "buttons": [], "auth": False}
        self.body_text = body_text
        self.on_click = on_click
        self.fills: list[tuple[str, str]] = []
        self.clicks: list[str] = []
        self.hidden_password_fills = 0
        self.wait_timeouts: list[int] = []

    async def evaluate(self, script: str) -> dict[str, Any]:
        return dict(self.eval_payload)

    def locator(self, selector: str) -> _FakeChromeLocator:
        return _FakeChromeLocator(self, selector)

    def get_by_role(self, role: str, *, name: Any) -> _FakeChromeLocator:
        assert role == "button"
        return _FakeChromeLocator(self, "", role_name=name)

    async def wait_for_load_state(self, state: str, *, timeout: int = 5_000) -> None:
        self.wait_timeouts.append(timeout)

    async def inner_text(self, selector: str) -> str:
        return self.body_text


def test_chrome_page_visible_only_snapshot_excludes_hidden_inputs_and_keeps_file_upload() -> None:  # S36-01
    js = chrome_page_mod._SNAPSHOT
    assert "el.type !== 'file'" in js
    assert "auth_controls" in js and "has_next_button" in js

    page = _FakeChromePage(
        [],
        eval_payload={
            "fields": [
                {
                    "id": "f1",
                    "kind": "text",
                    "widget": "native",
                    "visible": True,
                    "cached_options": None,
                    "label": "First name",
                    "required": True,
                    "options": [],
                    "value": "",
                    "error": False,
                    "message": "",
                },
                {
                    "id": "f2",
                    "kind": "file",
                    "widget": "native",
                    "visible": False,
                    "cached_options": None,
                    "label": "Resume",
                    "required": True,
                    "options": [],
                    "value": "",
                    "error": False,
                    "message": "",
                },
            ],
            "markers": [],
            "frames": [],
            "buttons": ["Next"],
            "auth": False,
            "auth_controls": [
                {"id": "a1", "kind": "password", "label": "Password", "visible": False},
            ],
            "cues": ["Apply for Senior Engineer"],
            "has_next_button": True,
        },
    )
    snap = asyncio.run(ChromePage(cast(Any, page)).snapshot())
    assert snap.auth is False
    assert snap.auth_step == "none"
    assert snap.has_next_button is True
    assert snap.final is False
    assert [f.id for f in snap.fields] == ["f1", "f2"]
    assert snap.fields[0].visible is True
    assert snap.fields[1].kind == "file" and snap.fields[1].visible is False and snap.fields[1].required is True


def test_chrome_page_hidden_password_rejected_and_split_auth_buttons_clicked() -> None:  # S36-01, D9
    secret = "SecretPass!99"
    # 1. Hidden-only password fails closed with PageError("hidden_input", "login") and 0 hidden fills
    hidden_only = _FakeChromePage(
        [
            _FakeNode("input", "email", "Email", visible=True, auth_id="a1"),
            _FakeNode("input", "password", "Password", visible=False, auth_id="a2"),
            _FakeNode("button", "button", "Create account", visible=True, auth_id="a3"),
            _FakeNode("button", "button", "Sign in", visible=True, auth_id="a4"),
        ]
    )
    cp_hidden = ChromePage(cast(Any, hidden_only))
    with pytest.raises(PageError) as exc_info:
        asyncio.run(cp_hidden.auth("login", "pat@example.test", secret))
    assert exc_info.value.code == "hidden_input"
    assert hidden_only.hidden_password_fills == 0
    assert secret not in str(exc_info.value)

    with pytest.raises(PageError) as ctrl_exc:
        asyncio.run(cp_hidden.fill_auth_control("a2", secret))
    assert ctrl_exc.value.code == "hidden_input"
    assert hidden_only.hidden_password_fills == 0

    # 2. Split auth button clicks "Sign in" rather than "Create account" when both exist in DOM
    hidden_pw_after = _FakeNode("input", "password", "Hidden pw", visible=False, auth_id="a9")
    visible_pw = _FakeNode("input", "password", "Password", visible=True, auth_id="a2")

    def on_signin(node: _FakeNode) -> None:
        if node.label == "Sign in":
            visible_pw.visible = False  # logged in; only hidden password node remains in DOM

    login_page = _FakeChromePage(
        [
            _FakeNode("input", "email", "Email", visible=True, auth_id="a1"),
            visible_pw,
            hidden_pw_after,
            _FakeNode("button", "button", "Create account", visible=True, auth_id="a3"),
            _FakeNode("button", "button", "Sign in", visible=True, auth_id="a4"),
        ],
        on_click=on_signin,
    )
    cp_login = ChromePage(cast(Any, login_page))
    res = asyncio.run(cp_login.auth("login", "pat@example.test", secret))
    assert res == "ok"
    assert login_page.hidden_password_fills == 0
    assert login_page.clicks == ["a4"] and "a3" not in login_page.clicks

    # 3. fill_auth_control, click_auth, wait_settle (clamped <= 4000ms), and visible-only enter_code
    code_input = _FakeNode("input", "code", "Verification code", visible=True, auth_id="a5")
    hidden_code = _FakeNode("input", "code", "Hidden code", visible=False, auth_id="a6")
    verify_btn = _FakeNode("button", "button", "Verify", visible=True, auth_id="a7")

    def on_verify(node: _FakeNode) -> None:
        if node.label == "Verify":
            code_input.visible = False

    code_page = _FakeChromePage([hidden_code, code_input, verify_btn], on_click=on_verify)
    cp_code = ChromePage(cast(Any, code_page))
    asyncio.run(cp_code.fill_auth_control("a5", "123456"))
    asyncio.run(cp_code.click_auth("a7"))
    asyncio.run(cp_code.wait_settle(9999))
    assert code_page.wait_timeouts[-1] <= 4000
    assert ("a5", "123456") in code_page.fills and "a7" in code_page.clicks

    # enter_code skips hidden code inputs and succeeds when only hidden code remains after submit
    code_input.visible = True
    code_page2 = _FakeChromePage([hidden_code, code_input, verify_btn], on_click=on_verify)
    assert asyncio.run(ChromePage(cast(Any, code_page2)).enter_code("654321")) is True
    assert ("a6", "654321") not in code_page2.fills and ("a5", "654321") in code_page2.fills
