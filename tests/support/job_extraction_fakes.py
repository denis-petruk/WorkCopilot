"""Shared test helpers extracted from the former test_extraction_quality."""

from __future__ import annotations

from pydantic import BaseModel


class _Item(BaseModel):
    name: str
    year: int | None = None


class _Doc(BaseModel):
    title: str
    items: list[_Item] = []
    tags: list[str] = []
