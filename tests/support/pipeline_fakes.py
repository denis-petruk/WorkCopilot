"""One synthetic posting."""

from __future__ import annotations

from job_automation.jobs.domain.models import ProviderPosting


def posting(number: int = 1, **changes: str) -> ProviderPosting:
    return ProviderPosting.model_validate({
        "source_id": f"example:{number}", "url": f"https://job-boards.greenhouse.io/example/jobs/{number}",
        "title": "Python Developer", "company": f"Example {number}", "country": "CA", "place": "Toronto, ON",
        **changes,
    })  # fmt: skip
