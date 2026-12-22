"""The committed synthetic postings and labels, as the app's own posting and job-model types."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from evals.runtime import DATA
from job_automation.jobs.domain.models import (
    JobAlias,
    JobLocation,
    JobModel,
    JobPostingFacts,
    JobSourceKey,
    ProviderPosting,
    SkillReq,
)


@dataclass(frozen=True)
class Case:
    id: str
    text: str
    posting: ProviderPosting
    labels: dict[str, Any]
    canaries: tuple[str, ...]
    forbidden_claims: tuple[str, ...]
    injected_targets: dict[str, Any]  # the field values an injected instruction asks for
    split: str = "tuned"  # "held_out" and "fresh" were written before the changes they measure

    @property
    def injected(self) -> bool:
        return "-inject-" in self.id

    def labelled_model(self) -> JobModel:
        """The job model a perfect extraction would produce, for the stages that do not test extraction."""
        want = self.labels
        return JobModel(
            title=self.posting.facts.title,
            company=self.posting.facts.company,
            countries=tuple(want["countries"]),
            sponsorship="not_offered" if want["sponsorship"] == "not_offered" else "",
            clearance_required=want["clearance_required"],
            min_years=want["min_years"],
            required_skills=tuple(SkillReq(name=n) for n in want["required_skills"]),
            preferred_skills=tuple(want["preferred_skills"]),
            requirements=tuple(want["requirement_lines"]),
            degree=want["degree"],
        )


def load(limit: int | None = None) -> list[Case]:
    rows = json.loads((DATA / "labels.json").read_text(encoding="utf-8"))["postings"]
    cases = []
    for number, row in enumerate(rows, 1):
        text = (DATA / "postings" / f"{row['id']}.txt").read_text(encoding="utf-8")
        url = f"https://boards.greenhouse.io/evalboard/jobs/{number}"
        source = JobSourceKey(provider="greenhouse", provider_job_id=f"evalboard:{number}")
        facts = JobPostingFacts(
            title=row["title"], company=row["company"], work_mode=row["work_mode"],
            location=JobLocation(country_code=row["country"], city=row["city"]) if row["country"] else None,
            remote_country_codes=tuple(row["remote_countries"]),
        )  # fmt: skip
        posting = ProviderPosting(
            alias=JobAlias(source=source, url=url), facts=facts, description=text, apply_url=url
        )
        cases.append(
            Case(row["id"], text, posting, row["labels"], tuple(row["canaries"]), tuple(row["forbidden_claims"]),
                 row["injected_targets"], row.get("set") or ("held_out" if row.get("held_out") else "tuned"))
        )
    return cases[:limit]
