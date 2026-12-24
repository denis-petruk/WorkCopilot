"""The same file is read again after the reading changed (synthetic)."""

from __future__ import annotations

from datetime import UTC, datetime

from job_automation.candidate.domain.intake import ExtractedResume

_NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)
_SOURCE = """Pat Doe
pat.doe@example.test

Experience
Data Developer, Harbor Mills
2024 - 2025
Analyst, Tide Works
2020 - 2021
"""


def _payload(**role: str) -> ExtractedResume:
    return ExtractedResume.model_validate({"experience": [{
        "company": "Harbor Mills", "title": "Data Developer", "start_date": "2024", "end_date": "2025", **role,
    }]})  # fmt: skip



