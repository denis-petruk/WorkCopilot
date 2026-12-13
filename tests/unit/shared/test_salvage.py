"""LLM output salvage."""

from __future__ import annotations

from job_automation.shared.llm import (
    salvage,
)
from tests.support.job_extraction_fakes import _Doc


def test_salvage_drops_only_the_invalid_field() -> None:  # EQ-05
    doc = salvage(_Doc, {"title": "t", "items": [{"name": "a", "year": "x"}, {"name": "b"}]})
    assert doc is not None and [(i.name, i.year) for i in doc.items] == [("a", None), ("b", None)]


def test_salvage_drops_only_the_invalid_item() -> None:  # EQ-05
    items = [{"name": "a"}, {"year": 3}, {"name": "c"}, {"name": 7}]
    doc = salvage(_Doc, {"title": "t", "items": items, "tags": [1, "x"]})
    assert doc is not None and [i.name for i in doc.items] == ["a", "c"] and doc.tags == ["x"]


def test_salvage_returns_none_when_the_root_is_unusable() -> None:  # EQ-05
    assert salvage(_Doc, {"items": []}) is None and salvage(_Doc, ["nope"]) is None
    data = {"title": "t", "items": [{"name": 1}]}
    salvage(_Doc, data)
    assert data == {"title": "t", "items": [{"name": 1}]}  # the caller's data is never mutated
