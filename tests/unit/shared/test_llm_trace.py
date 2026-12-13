"""LLM trace schema registry."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from job_automation.shared import llm_trace
from job_automation.shared.llm_trace import Identity, RequestedOptions


def _identity(schema_id: str, prompt_id: str) -> Identity:
    return Identity(
        model_role="MODEL_EXTRACT",
        requested_model="qwen3:8b",
        prompt_id=prompt_id,  # type: ignore[arg-type]
        schema_id=schema_id,  # type: ignore[arg-type]
        requested_options=RequestedOptions(),
    )


def test_llm_trace_accepts_jobmodel() -> None:
    schema_id, prompt_id = llm_trace._SCHEMA_PROMPTS["JobModel"]
    assert (schema_id, prompt_id) == ("JobModel", "jobs.extract_requirements")
    assert _identity(schema_id, prompt_id).schema_id == "JobModel"


def test_llm_trace_unknown_schema_is_unregistered() -> None:
    assert "NoSuchSchema" not in llm_trace._SCHEMA_PROMPTS
    assert _identity("unregistered", "unregistered").schema_id == "unregistered"
    with pytest.raises(ValidationError):
        _identity("NoSuchSchema", "unregistered")


def test_inference_metrics_count_fields_are_nonnegative_ints() -> None:
    fields = (
        "requirements_n",
        "duties_n",
        "unverified_dropped",
        "duties_capped",
        "qualification_dropped",
        "non_skill_n",
        "generic_dropped",
        "domain_moved",
        "preferred_moved",
    )
    metrics = llm_trace.InferenceMetrics(**dict.fromkeys(fields, 2))
    assert all(getattr(metrics, name) == 2 for name in fields)
    with pytest.raises(ValidationError):
        llm_trace.InferenceMetrics(duties_capped=-1)
