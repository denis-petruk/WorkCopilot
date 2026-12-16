"""S31-02: pure P1 routing edges over hand-built RunState dicts (AC S31-02, S31-01 recursion budget)."""

from __future__ import annotations

import copy
import json
import types
import unicodedata
from typing import Any, Literal, Union, cast, get_args, get_origin, get_type_hints, is_typeddict

import pytest

from job_automation.jobs import ports
from job_automation.orchestration.run_edges import (
    GRAPH_VERSION,
    CaptchaPayload,
    DocReviewPayload,
    FinalReviewPayload,
    ParkedItem,
    QuestionItem,
    ResolveAskPayload,
    ResolveSelectPayload,
    RunState,
    recursion_limit,
    route_after_captcha,
    route_after_doc_review,
    route_after_fetch,
    route_after_final_review,
    route_after_form,
    route_after_form_fill,
    route_after_score,
    route_after_tailor,
    sanitize_label,
)


def _state(**overrides: Any) -> RunState:
    base: Any = {
        "graph_version": GRAPH_VERSION,
        "run_id": "run-1",
        "page_offset": 0,
        "requests_used": 1,
        "batch_ref": None,
        "batch": ["k1", "k2"],
        "batch_index": 0,
        "postings": {},
        "ranked": [],
        "tailored_count": 0,
        "current": None,
        "gate": None,
        "hard_flags": [],
        "docs": {},
        "cursor": None,
        "review_rounds": 0,
        "doc_revisions": 0,
        "last_decision": None,
        "resolve_queue": [],
        "resolve_mode": "off",
        "outcomes": [],
        "calls": 0,
        "stopped": None,
        "error": None,
    }
    base.update(overrides)
    return cast(RunState, base)


def _posting(key: str, route: str) -> dict[str, Any]:
    return {
        "job_key": key,
        "identity": f"id-{key}",
        "employer": "Acme",
        "route": route,
        "reason": None,
        "detail": None,
        "score": None,
        "artifacts": {},
    }


FETCH_CASES = [
    pytest.param(_state(batch=["k1"], batch_index=0), "score_posting", id="batch-has-postings"),
    pytest.param(_state(batch=[], batch_index=0), "report", id="empty-batch"),
    pytest.param(_state(batch=["k1"], stopped="requests_exhausted"), "report", id="stopped"),
]

SCORE_CASES = [
    pytest.param(_state(batch=["k1", "k2"], batch_index=1), "score_posting", id="more-in-batch"),
    pytest.param(
        _state(batch=["k1"], batch_index=1, ranked=["k1"]), "rank", id="batch-done-with-passes"
    ),
    pytest.param(_state(batch=["k1"], batch_index=1), "fetch_page", id="batch-done-no-pass"),
    pytest.param(
        _state(batch=["k1", "k2"], batch_index=1, stopped="error"), "report", id="stopped"
    ),
]

TAILOR_CASES = [
    pytest.param(
        _state(current="k1", postings={"k1": _posting("k1", "proceed")}), "form", id="proceed"
    ),
    pytest.param(_state(current=None), "report", id="no-current"),
    pytest.param(
        _state(current="k1", postings={"k1": _posting("k1", "proceed")}, stopped="error"),
        "report",
        id="stopped",
    ),
]

FORM_CASES = [
    pytest.param(_state(last_decision="cancelled"), "report", id="cancelled"),
    pytest.param(_state(last_decision=None), "record", id="no-decision"),
    pytest.param(_state(last_decision="done"), "record", id="done"),
]


@pytest.mark.parametrize(("state", "expected"), FETCH_CASES)
def test_route_after_fetch(state: RunState, expected: str) -> None:
    before = copy.deepcopy(state)
    assert route_after_fetch(state) == expected
    assert state == before


@pytest.mark.parametrize(("state", "expected"), SCORE_CASES)
def test_route_after_score(state: RunState, expected: str) -> None:
    before = copy.deepcopy(state)
    assert route_after_score(state) == expected
    assert state == before


@pytest.mark.parametrize(("state", "expected"), TAILOR_CASES)
def test_route_after_tailor(state: RunState, expected: str) -> None:
    before = copy.deepcopy(state)
    assert route_after_tailor(state) == expected
    assert state == before


@pytest.mark.parametrize(("state", "expected"), FORM_CASES)
def test_route_after_form(state: RunState, expected: str) -> None:
    before = copy.deepcopy(state)
    assert route_after_form(state) == expected
    assert state == before


def test_edge_unknown_state_fails_closed() -> None:
    unknown_route = _state(current="k1", postings={"k1": _posting("k1", "bogus_route")})
    assert route_after_tailor(unknown_route) == "report"

    unknown_decision = _state(current="k1", last_decision="submit_everything")
    result: str = route_after_form(unknown_decision)
    assert result in ("report", "record")
    assert result != "submit"

    missing_posting = _state(current="ghost")
    assert route_after_tailor(missing_posting) == "report"


def test_p2_tailor_routes_proceed_to_doc_review() -> None:
    state = _state(current="k1", postings={"k1": _posting("k1", "proceed")}, interactive=True)
    assert route_after_tailor(state) == "doc_review"


def test_recursion_limit_formula() -> None:
    # D11: 4 + max_requests*11 + run_max_postings*(4 + 2*3 + 3) + 10
    assert recursion_limit(1, 1) == 4 + 11 + 13 + 10
    assert recursion_limit(3, 3) == 4 + 33 + 39 + 10
    assert recursion_limit(10, 5) == 4 + 110 + 65 + 10
    assert recursion_limit(3, 3) > 25


# --- P2 (S6): interrupt edges, S31-02 -------------------------------------------------

DOC_REVIEW_CASES = [
    pytest.param(_state(last_decision="approve"), "form_fill", id="approve"),
    pytest.param(_state(last_decision="revise", doc_revisions=2), "doc_review", id="revise-under-cap"),
    pytest.param(_state(last_decision="revise", doc_revisions=3), "record", id="revise-cap-parks"),
    pytest.param(_state(last_decision="cancel"), "record", id="cancel-skips-posting"),
    pytest.param(_state(last_decision="eof"), "record", id="eof"),
    pytest.param(_state(last_decision=None), "record", id="no-decision"),
]

FORM_FILL_CASES = [
    pytest.param(_state(last_decision="captcha"), "captcha", id="captcha"),
    pytest.param(_state(last_decision="review"), "final_review", id="review"),
    pytest.param(_state(last_decision="auto_submit"), "submit", id="auto-submit"),
    pytest.param(_state(last_decision="parked"), "record", id="parked"),
    pytest.param(_state(last_decision="skipped"), "record", id="skipped"),
    pytest.param(_state(last_decision="blocked"), "record", id="blocked"),
    pytest.param(
        _state(last_decision="missing_fact", resolve_mode="ask_current"),
        "resolve",
        id="missing-fact-resolve",
    ),
    pytest.param(_state(last_decision="missing_fact", resolve_mode="off"), "record", id="missing-fact-off"),
    pytest.param(_state(last_decision=None), "record", id="no-decision"),
]

_FUTURE = "2999-01-01T00:00:00Z"
_PAST = "1970-01-01T00:00:00Z"


def _cursor(deadline: str | None) -> Any:
    return {
        "page_index": 0,
        "filled_pages": [],
        "phase": "captcha",
        "captcha_deadline": deadline,
    }

CAPTCHA_CASES = [
    pytest.param(_state(last_decision="done", cursor=_cursor(_FUTURE)), "form_fill", id="done"),
    pytest.param(_state(last_decision="timeout", cursor=_cursor(_FUTURE)), "record", id="timeout"),
    pytest.param(_state(last_decision="done", cursor=_cursor(_PAST)), "record", id="deadline-passed"),
    pytest.param(_state(last_decision=None, cursor=_cursor(_FUTURE)), "record", id="no-decision"),
]

FINAL_REVIEW_CASES = [
    pytest.param(_state(last_decision="submit"), "submit", id="submit"),
    pytest.param(_state(last_decision="changes", review_rounds=1), "form_fill", id="changes-under-cap"),
    pytest.param(_state(last_decision="changes", review_rounds=3), "record", id="changes-cap-parks"),
    pytest.param(_state(last_decision="cancel"), "record", id="cancel"),
    pytest.param(_state(last_decision="eof"), "record", id="eof"),
    pytest.param(_state(last_decision="approve"), "record", id="not-a-final-review-value"),
]


@pytest.mark.parametrize(("state", "expected"), DOC_REVIEW_CASES)
def test_route_after_doc_review(state: RunState, expected: str) -> None:
    before = copy.deepcopy(state)
    assert route_after_doc_review(state) == expected
    assert state == before


@pytest.mark.parametrize(("state", "expected"), FORM_FILL_CASES)
def test_route_after_form_fill(state: RunState, expected: str) -> None:
    before = copy.deepcopy(state)
    assert route_after_form_fill(state) == expected
    assert state == before


@pytest.mark.parametrize(("state", "expected"), CAPTCHA_CASES)
def test_route_after_captcha(state: RunState, expected: str) -> None:
    before = copy.deepcopy(state)
    assert route_after_captcha(state) == expected
    assert state == before


@pytest.mark.parametrize(("state", "expected"), FINAL_REVIEW_CASES)
def test_route_after_final_review(state: RunState, expected: str) -> None:
    before = copy.deepcopy(state)
    assert route_after_final_review(state) == expected
    assert state == before


def test_graph_version_bumped_for_p2() -> None:
    assert GRAPH_VERSION >= 2


def test_unknown_decisions_never_submit() -> None:
    # Only the exact fill status "auto_submit" and the final-review value "submit" may reach submit.
    junk = ["SUBMIT", "", "auto-submit", "auto_submit ", "approve_all", "submit_all", None]
    for value in junk:
        state = _state(last_decision=value, cursor=_cursor(_FUTURE), resolve_mode="bogus")
        doc: str = route_after_doc_review(state)
        fill: str = route_after_form_fill(state)
        captcha: str = route_after_captcha(state)
        final: str = route_after_final_review(state)
        assert doc != "submit", value
        assert fill != "submit", value
        assert captcha != "submit", value
        assert final != "submit", value
    assert route_after_form_fill(_state(last_decision="submit")) == "record"
    assert route_after_form_fill(_state(last_decision="SUBMIT")) == "record"


def test_p2_ports_contracts_present() -> None:
    assert hasattr(ports, "InterruptHandler")
    assert hasattr(ports, "SubmitLedger")
    assert hasattr(ports, "FormStepPort")
    import inspect

    assert inspect.iscoroutinefunction(ports.FormStepPort.fill)
    assert inspect.iscoroutinefunction(ports.FormStepPort.submit)
    assert callable(ports.SubmitLedger.reserve)


def test_sanitize_label_strips_controls_and_caps_length() -> None:
    raw = "Employer\x00\x07 name\n\t" + "x" * 500
    label = sanitize_label(raw)
    assert len(label) <= 200
    assert not any(unicodedata.category(ch) == "Cc" for ch in label)
    assert label.startswith("Employer name")
    assert sanitize_label("Email address\xa0*") == "Email address\xa0*"


_PRIMITIVE = (str, int, float, bool, type(None))
_PAYLOAD_TYPES = (
    CaptchaPayload,
    DocReviewPayload,
    FinalReviewPayload,
    ResolveSelectPayload,
    ResolveAskPayload,
    ParkedItem,
    QuestionItem,
)


def _json_safe(tp: Any) -> bool:
    if tp in _PRIMITIVE or is_typeddict(tp):
        return True
    origin = get_origin(tp)
    if origin is Literal:
        return all(isinstance(arg, _PRIMITIVE) for arg in get_args(tp))
    if origin is list or origin is Union or origin is types.UnionType:
        return all(_json_safe(arg) for arg in get_args(tp))
    return False


def test_payloads_json_primitives_and_sanitized() -> None:
    for cls in _PAYLOAD_TYPES:
        for name, tp in get_type_hints(cls).items():
            assert _json_safe(tp), f"{cls.__name__}.{name} is not JSON-primitive: {tp!r}"

    label = sanitize_label("Acme\x1b[31m\x00 Corp" + "y" * 400)
    doc: DocReviewPayload = {
        "kind": "doc_review",
        "job_key": "k1",
        "employer": label,
        "gate": "parked",
        "flags": [sanitize_label("DOCS:\x07flag")],
        "hints": [],
        "documents": [],
        "revisions_used": 0,
    }
    assert json.loads(json.dumps(doc)) == doc
    assert len(doc["employer"]) <= 200
    assert not any(unicodedata.category(ch) == "Cc" for ch in doc["employer"])


# --- S35-02 (S4): loop predicate after a parked posting ---------------------------------


def test_loop_continues_after_park_slot() -> None:
    # S35-02 happy: one posting parked (a park still uses a slot, count 1), cap 3, two ranked left -> loop (D5).
    from job_automation.orchestration.run_edges import loop_continues

    assert loop_continues(1, 3, 2, False) is True


def test_loop_stops_at_cap_or_exhausted() -> None:
    # S41-01b failure: the cap, the request budget or the end of results stops the loop, with an explicit cause.
    from job_automation.orchestration.run_edges import loop_continues, loop_stop_reason

    assert loop_continues(3, 3, 2, False) is False
    assert loop_stop_reason(filled=3, cap=3, requests_left=2, eof=False, error=False) == "quota_met"
    assert loop_continues(1, 3, 0, False) is False
    assert loop_stop_reason(filled=1, cap=3, requests_left=0, eof=False, error=False) == "requests_exhausted"
    assert loop_continues(1, 3, 2, True) is False
    assert loop_stop_reason(filled=1, cap=3, requests_left=2, eof=True, error=False) == "no_more_results"
    assert loop_stop_reason(filled=1, cap=3, requests_left=2, eof=False, error=True) == "error"
    assert loop_stop_reason(filled=1, cap=3, requests_left=2, eof=False, error=False) is None


def test_route_after_record_parked_slot_bounds_loop() -> None:
    # S35-02 failure (F5): the edge counts the parked posting's slot; at the cap it ends even with ranked left.
    from job_automation.orchestration.run_edges import route_after_record

    base: dict[str, Any] = {
        "stopped": None, "last_decision": "next", "resolve_mode": "off", "current": "b", "run_max_postings": 2,
        "requests_left": 2,
    }
    under_cap: Any = {**base, "tailored_count": 1, "ranked": ["b", "c"]}
    at_cap: Any = {**base, "tailored_count": 2, "ranked": ["b", "c"]}
    assert route_after_record(under_cap) == "tailor"  # 1 < 2
    assert route_after_record(at_cap) == "report"  # cap reached
    # S41-01: the page's ranked list is spent but the quota and the request budget are not: page on
    spent_page: Any = {**base, "tailored_count": 1, "ranked": [], "current": None}
    assert route_after_record(spent_page) == "fetch_page"
    no_budget: Any = {**spent_page, "requests_left": 0}
    assert route_after_record(no_budget) == "report"
