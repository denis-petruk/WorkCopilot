"""Synthetic facts and grounding shared by the tailoring tests."""

from __future__ import annotations

from typing import Any

from job_automation.tailoring.domain.documents import (
    BriefFact,
    EvidencePosition,
    Grounding,
    ModelBrief,
    TailoringFacts,
)

HIGHLIGHTS = (
    "Built a retrieval assistant with Python and FastAPI used by 30 support staff",
    "Moved services to Docker on AWS and cut deploy time from 40 to 8 minutes",
    "Wrote pytest suites for a billing API in Python",
    "Added SQL reports to PostgreSQL used by the finance team",
)


def facts(highlights: tuple[str, ...] = HIGHLIGHTS, **changes: Any) -> TailoringFacts:
    position = EvidencePosition(
        position_id="p1", title="Developer", company="Northwind Ledger", dates="2024", highlights=highlights
    )
    base: dict[str, Any] = {"header": (), "education": (), "skills": ("Python",), "positions": (position,)}
    return TailoringFacts(**(base | changes))


def grounding(allowed: str = "", company: str = "Zed", **changes: Any) -> Grounding:
    base: dict[str, Any] = {"terms": frozenset(), "exempt": (), "expected": ()}
    return Grounding(allowed=allowed, company=company, **(base | changes))


def brief(*texts: str) -> ModelBrief:
    """Facts F1.. of position P1, as the writer was shown them."""
    items = tuple(BriefFact(fact_id=f"F{n}", position_id="P1", text=text) for n, text in enumerate(texts, 1))
    return ModelBrief(
        posting="", facts="", fact_ids=tuple(f.fact_id for f in items), items=items, dropped=0,
        positions=(("P1", "p1", "Developer at Northwind Ledger"),),
    )  # fmt: skip
