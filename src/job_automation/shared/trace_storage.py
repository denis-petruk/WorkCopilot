"""Minimal trace payload contract for active extraction inference."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from job_automation.shared.llm_trace import ArtifactKind


class TracePayloadInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    artifact_kind: ArtifactKind
    content_type: Literal["application/json", "text/plain"]
    raw_text: str
    call_id: str | None = None
