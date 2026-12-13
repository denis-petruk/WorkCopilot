"""S31-03: the CLI driver maps interrupt payloads to the terminal prompts and keeps one browser page per posting."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, Literal

import pytest

from job_automation.entrypoints._run_driver import BrowserRunSession, PairBox, TerminalInterruptHandler
from job_automation.jobs.application.pipeline import run_pipeline
from job_automation.orchestration.run_edges import ResumeValue
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair
from tests.support.run_graph_fakes import (
    FakePage,
    FakeSession,
    ScriptedHandler,
    ScriptedSteps,
    graph_fakes,
    interactive_ports,
)


class _Prompts:
    """Fake terminal callbacks with the signatures of the unchanged `_terminal_*` functions."""

    def __init__(self) -> None:
        self.pauses: list[str] = []
        self.rows: list[tuple[tuple[str, str], ...]] = []
        self.pairs: list[DocumentPair] = []
        self.pause_answer = True
        self.review_answer: list[Decision] = []
        self.final_answer: list[Any] = []

    async def pause(self, reason: str) -> bool:
        self.pauses.append(reason)
        return self.pause_answer

    async def final(self, rows: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
        self.rows.append(rows)
        answer = self.final_answer.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer  # type: ignore[no-any-return]

    async def review(self, pair: DocumentPair) -> Decision:
        self.pairs.append(pair)
        return self.review_answer.pop(0)


def _handler(prompts: _Prompts, box: PairBox) -> TerminalInterruptHandler:
    return TerminalInterruptHandler(pause=prompts.pause, final_review=prompts.final, review=prompts.review, box=box)


def test_terminal_handler_maps_payloads() -> None:
    """S31-03: captcha -> pause, final_review -> rows, doc_review -> review of the run's pair; unknown fails closed."""
    from job_automation.benchmarks.forms import make_pair  # noqa: PLC0415

    prompts, box = _Prompts(), PairBox()
    box.pair = make_pair("k1")
    handler = _handler(prompts, box)
    captcha: Any = {"kind": "captcha", "job_key": "k1", "host": "h.example", "page_index": 0, "deadline": "x"}
    assert handler(captcha) == "done"
    prompts.pause_answer = False
    assert handler(captcha) == "timeout"
    assert prompts.pauses == ["CAPTCHA", "CAPTCHA"]
    prompts.final_answer = ["submit", "changes"]
    final: Any = {"kind": "final_review", "job_key": "k1", "pages": 2, "unresolved_labels": ["Phone"], "round": 0}
    assert handler(final) == "submit" and handler(final) == "changes"
    assert ("Unresolved", "Phone") in prompts.rows[0]
    prompts.review_answer = [Decision("approve"), Decision("revise", "letter", "x")]
    doc: Any = {"kind": "doc_review", "job_key": "k1", "employer": "E", "gate": "passed", "flags": [],
                "hints": [], "documents": [], "revisions_used": 0}
    assert handler(doc) == "approve" and handler(doc) == "revise"
    assert prompts.pairs == [box.pair, box.pair] and box.revise_kind == "letter"
    assert handler({"kind": "nonsense"}) == "cancel"  # type: ignore[arg-type]
    prompts.final_answer = [EOFError()]
    assert handler(final) == "eof"


def test_ctrl_c_at_final_review_reports_paused() -> None:
    """S31-03: Ctrl-C at the final review pauses the run; the click never happens."""
    prompts, box = _Prompts(), PairBox()
    prompts.review_answer = [Decision("approve")]
    prompts.final_answer = [KeyboardInterrupt()]
    fakes, session = graph_fakes(), FakeSession()
    steps = ScriptedSteps(["review"])
    ports = interactive_ports(fakes, _handler(prompts, box), steps, session)  # type: ignore[arg-type]
    ports = replace(ports, tailor=_boxed(ports.tailor, box))
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert report.stopped == "paused" and steps.clicks == 0
    assert "run --resume" in report.next_step


def test_final_review_shows_live_page_rows_and_payload_has_no_values() -> None:
    """Plan S8: the owner sees every non-file field's label/value from the page the driver holds (D27: not in state)."""
    from job_automation.forms.domain.page import FormField, PageSnapshot  # noqa: PLC0415

    snapshot = PageSnapshot(
        fields=(
            FormField(id="a", label="Full name", value="Ada Synthetic"),
            FormField(id="b", label="Resume", kind="file", value="resume.pdf"),
            FormField(id="c", label="Phone", value="+000 111"),
        )
    )

    class _LivePage(FakePage):
        async def snapshot(self) -> PageSnapshot:
            return snapshot

    @asynccontextmanager
    async def launcher(key: str, url: str) -> AsyncIterator[Any]:
        yield _LivePage()

    prompts = _Prompts()
    prompts.final_answer = ["submit"]

    async def main() -> ResumeValue:
        session = BrowserRunSession(launcher)
        session.loop = asyncio.get_running_loop()
        await asyncio.to_thread(session.open_page, "k1", "https://x.example/a")
        handler = TerminalInterruptHandler(
            pause=prompts.pause, final_review=prompts.final, review=prompts.review, box=PairBox(), session=session
        )
        final: Any = {"kind": "final_review", "job_key": "k1", "pages": 2, "unresolved_labels": ["Phone"], "round": 0}
        answer = await asyncio.to_thread(handler, final)
        await session.aclose()
        return answer

    assert asyncio.run(main()) == "submit"
    assert prompts.rows[0] == (
        ("Full name", "Ada Synthetic"),
        ("Phone", "+000 111"),
        ("Pages filled", "2"),
        ("Unresolved", "Phone"),
    )
    fakes, session2 = graph_fakes(), FakeSession()
    seen = ScriptedHandler(doc_review=["approve"], final_review=["submit"])
    ports = interactive_ports(fakes, seen, ScriptedSteps(["review"]), session2)
    asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    payload = seen.payloads[1]
    assert set(payload) == {"kind", "job_key", "pages", "unresolved_labels", "round"}


def _terminal_handler(box: PairBox) -> TerminalInterruptHandler:
    from job_automation.entrypoints._job_search import (  # noqa: PLC0415
        _terminal_final_review,
        _terminal_pause,
        _terminal_review,
    )

    async def pause(reason: str) -> bool:
        return await _terminal_pause(reason, user="")

    return TerminalInterruptHandler(pause=pause, final_review=_terminal_final_review, review=_terminal_review, box=box)


@pytest.mark.parametrize("answers", [[], ["a"]], ids=["doc_review", "final_review"])
def test_real_prompts_eof_cancels_without_error(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> None:
    """D20: EOF at the real doc review or final review cancels the posting; it is not an error and not recorded."""
    script = list(answers)

    def fake_input(prompt: str = "") -> str:
        if script:
            return script.pop(0)
        raise EOFError

    monkeypatch.setattr("builtins.input", fake_input)
    box = PairBox()
    fakes, session = graph_fakes(), FakeSession()
    steps = ScriptedSteps(["review"])
    ports = interactive_ports(fakes, _terminal_handler(box), steps, session)  # type: ignore[arg-type]
    ports = replace(ports, tailor=_boxed(ports.tailor, box))
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert not report.error and report.stopped != "error"
    assert report.form_status == "cancelled" and fakes.recorded == [] and steps.clicks == 0


def _boxed(tailor: Any, box: PairBox) -> Any:
    from job_automation.entrypoints._run_driver import track_pairs  # noqa: PLC0415

    return track_pairs(tailor, box)


def test_browser_session_reuses_page() -> None:
    """S31-03: the page opens once per posting, is reused, and is closed once at the end."""
    events: list[str] = []

    @asynccontextmanager
    async def launcher(key: str, url: str) -> AsyncIterator[Any]:
        events.append(f"open:{key}")
        try:
            yield FakePage()
        finally:
            events.append(f"close:{key}")

    async def main() -> tuple[Any, Any, Any]:
        session = BrowserRunSession(launcher)
        session.loop = asyncio.get_running_loop()
        first = await asyncio.to_thread(session.open_page, "k1", "https://x.example/a")
        again = session.page("k1")
        second = await asyncio.to_thread(session.open_page, "k1", "https://x.example/a")
        await session.aclose()
        return first, again, second

    first, again, second = asyncio.run(main())
    assert first is again is second
    assert events == ["open:k1", "close:k1"]
