"""Map structured parser output without inferring personal or legal facts.

Mapping preserves provenance: a collection or scalar absent from the supplied
extraction is left unset, so the merge can distinguish an explicit empty value
from an omitted one and never erase an established fact by default.
"""

import json
from collections import Counter
from collections.abc import Mapping
from typing import Any

from job_automation.candidate.models import Candidate
from job_automation.shared.ids import stable_id


def map_candidate(raw: Mapping[str, Any]) -> Candidate:
    data = dict(raw.get("candidate", raw))
    if "social_links" in data:
        data["links"] = data.pop("social_links")
    if "certifications" in data:
        data["credentials"] = data.pop("certifications")
    if isinstance(data.get("interests"), list):
        data["interests"] = {"items": data["interests"]}

    def skills(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "skill_id": item.get("skill_id", item.get("name", "")),
                "proficiency": item.get("proficiency"),
            }
            for item in items
            if item.get("status", "Confirmed") != "Missing"
        ]

    if "skills" in data:
        data["skills"] = skills(data["skills"])
    counts: Counter[tuple[str, str]] = Counter()

    def next_id(prefix: str, payload: Mapping[str, Any], *scope: str) -> str:
        content = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        key = (prefix, content)
        occurrence = counts[key]
        counts[key] += 1
        return stable_id(prefix, *scope, content, occurrence=occurrence)

    experience = data.pop("experience", None)
    if experience is not None:
        employment = list(data.get("employment", []))
        companies: dict[str, dict[str, Any]] = {}
        for item in experience:
            company = item["company"]
            position = {**item, "skills": skills(item.get("skills", []))}
            position.pop("company", None)
            position["position_id"] = next_id("position", position, company)
            if company not in companies:
                companies[company] = {
                    "employment_id": stable_id("employment", company),
                    "company": company,
                    "positions": [],
                }
            companies[company]["positions"].append(position)
        employment.extend(companies.values())
        data["employment"] = employment
    if "projects" in data:
        projects = []
        for item in data["projects"]:
            project = dict(item)
            project["skills"] = skills(project.get("skills", []))
            if "project_id" not in project:
                project["project_id"] = next_id("project", project)
            projects.append(project)
        data["projects"] = projects
    return Candidate.model_validate(data)
