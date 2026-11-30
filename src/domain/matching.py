"""Candidate-to-Job match report domain model."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class MatchReport(BaseModel):
    """Minimal 1-100 match result paired alongside Job and Candidate."""

    score: int = Field(ge=1, le=100, description="1-100 match score used for ranking.")
    decision: Literal["apply", "review", "no-apply"]
    matched_skills: list[str] = Field(default_factory=list)
    missing_required: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
