"""Offline characterization tests for Candidate domain mapping."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from job_automation.candidate.extraction import map_candidate


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        pytest.param({}, {}, id="omitted"),
        pytest.param({"languages": []}, {"languages": []}, id="explicit-empty"),
        pytest.param({"languages": ["Demo"]}, {"languages": ["Demo"]}, id="provided"),
    ],
)
def test_mapping_preserves_supplied_languages(
    extra: dict[str, object], expected: dict[str, object]
) -> None:
    candidate = map_candidate({"first_name": "Test", "last_name": "Example", **extra})

    assert candidate.model_dump(include={"languages"}, exclude_unset=True) == expected


def test_mapping_reports_missing_family_name() -> None:
    with pytest.raises(ValidationError) as caught:
        map_candidate({"first_name": "Test"})

    errors = {(error["loc"], error["type"]) for error in caught.value.errors()}
    assert (("last_name",), "missing") in errors
