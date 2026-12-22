"""What a model trace may hold: registered names, a screened model tag and safe run keys, never free text."""

from __future__ import annotations

from job_automation.shared.llm_trace import (
    TraceEvent,
    TracePublisher,
    observe_inference,
    run_trace,
    run_trace_fields,
    safe_model_identifier,
)


def test_a_model_name_that_is_not_a_plain_tag_is_masked() -> None:
    assert [safe_model_identifier(tag) for tag in ("qwen3:8b", "nvidia/model-1")] == ["qwen3:8b", "nvidia/model-1"]
    for unsafe in ("", "../x", "a/../b", "./a", "a/.", "me@example.test", "two words", "x" * 129):
        assert safe_model_identifier(unsafe) == "unavailable", unsafe


def test_a_call_row_names_only_registered_schemas_and_drops_unknown_counts() -> None:
    events: list[TraceEvent] = []
    publisher = TracePublisher(events.append)
    for schema, counts in (("JobModel", {"eval_count": 2, "other": 7}), ("NoSuchSchema", {"eval_count": -1})):
        with observe_inference(publisher) as attempt:
            assert attempt is not None
            attempt.start(schema, "MODEL_EXTRACT", "qwen3:8b")
            attempt.complete("server/says", counts)

    calls = [event for event in events if event.event_type.startswith("call.")]
    assert [(c.schema_id, c.prompt_id, c.model) for c in calls[:2]] == [
        ("JobModel", "jobs.extract_requirements", "qwen3:8b")
    ] * 2
    assert calls[1].metrics is not None and calls[1].metrics.model_dump(exclude_none=True) == {"eval_count": 2}
    assert [c.event_type for c in calls[2:]] == ["call.started"]  # a negative count: the row is not written
    assert calls[2].schema_id == "unregistered"


def test_run_keys_reach_a_row_only_when_they_are_enums_or_small_numbers() -> None:
    with run_trace("extract", "run-1", {"posting_ordinal": 2, "form_site_kind": "greenhouse", "url": "https://x"}):
        assert run_trace_fields() == {
            "node": "extract", "run_id": "run-1", "posting_ordinal": 2, "form_site_kind": "greenhouse",
        }  # fmt: skip
    with run_trace("form", "run-1", {"posting_ordinal": 4, "form_site_kind": "me@example.test"}):
        assert run_trace_fields() == {"node": "form", "run_id": "run-1"}
    assert run_trace_fields() == {}
