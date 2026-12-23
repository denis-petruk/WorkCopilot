"""Synthetic facts shared by the tailoring tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from job_automation.tailoring.domain.documents import EvidencePosition, EvidenceProject, TailoringFacts
from job_automation.tailoring.domain.evidence import CredentialStatus
from job_automation.tailoring.domain.truth import Grounding, grounding

HIGHLIGHTS = (
    "Built a retrieval assistant with Python and FastAPI used by 30 support staff",
    "Moved services to Docker on AWS and cut deploy time from 40 to 8 minutes",
    "Wrote pytest suites for a billing API in Python",
    "Integrated the Stripe payments API for the finance team",
)
EARLIER = ("Maintained REST endpoints for 3 regional offices",)


def facts(**changes: Any) -> TailoringFacts:
    base: dict[str, Any] = {
        "positions": (
            EvidencePosition(
                company="Northwind Ledger", title="Developer", dates="Mar 2024 – Present", highlights=HIGHLIGHTS
            ),
            EvidencePosition(
                company="Lakeside Systems", title="Analyst", dates="Jan 2021 – Feb 2024", highlights=EARLIER
            ),
        ),
        "projects": (EvidenceProject(name="Shelfwise", highlights=("A stock app with automated tests",)),),
        "skills": ("Python", "Git", "MongoDB"),
        "skill_lines": ("Languages: Python", "Other: Git, MongoDB"),
        "education": ("BSc, Computing, Harbor College (expected Apr 2027)",),
        "summary": "Python developer with five years of experience.",
    }  # fmt: skip
    return TailoringFacts(**(base | changes))


def known(evidence: TailoringFacts | None = None, kin: Mapping[str, frozenset[str]] | None = None) -> Grounding:
    """What the tests' facts allow; ``kin`` names family words of a skill."""
    return grounding(
        evidence or facts(), ("Kafka",), lambda names: kin or {},
        (CredentialStatus(("BSc", "Computing", "Harbor College"), end="2027-04", expected=True),),
    )  # fmt: skip
