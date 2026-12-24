"""The committed synthetic postings and labels, as the app's own posting and job-model types."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pycountry

from evals.runtime import DATA
from job_automation.jobs.domain.models import (
    AskedSkill,
    JobModel,
    ProviderPosting,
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
            score=100,
            countries=tuple(want["countries"]),
            sponsorship="not_offered" if want["sponsorship"] == "not_offered" else "",
            clearance="clearance" if want["clearance_required"] else "",
            min_years=want["min_years"],
            required_skills=tuple(AskedSkill(name=n) for n in want["required_skills"]),
            preferred_skills=tuple(want["preferred_skills"]),
            requirements=tuple(want["requirement_lines"]),
        )


def load(limit: int | None = None) -> list[Case]:
    rows = json.loads((DATA / "labels.json").read_text(encoding="utf-8"))["postings"]
    cases = []
    for number, row in enumerate(rows, 1):
        text = (DATA / "postings" / f"{row['id']}.txt").read_text(encoding="utf-8")
        url = f"https://boards.greenhouse.io/evalboard/jobs/{number}"
        country = row["country"] or (*row["remote_countries"], "CA")[0]
        name = pycountry.countries.get(alpha_2=country).name
        posting = ProviderPosting(
            source_id=f"evalboard:{number}", url=url, title=row["title"], company=row["company"], country=country,
            place=f"{row['city']}, {name}" if row["city"] else f"Remote, {name}",
        )  # fmt: skip
        cases.append(
            Case(row["id"], text, posting, row["labels"], tuple(row["canaries"]), tuple(row["forbidden_claims"]),
                 row["injected_targets"], row.get("set") or ("held_out" if row.get("held_out") else "tuned"))
        )
    return cases[:limit]
