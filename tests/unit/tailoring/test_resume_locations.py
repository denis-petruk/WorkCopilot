"""Stage 25 résumé locations: full header and position places (S25-05)."""

from __future__ import annotations

from typing import Any

from job_automation.candidate.domain.models import Candidate
from job_automation.tailoring.domain.documents import (
    ResumeParts,
    format_place,
    render_resume,
    select_evidence,
)


def _candidate(location: dict[str, Any], positions: list[dict[str, Any]]) -> Candidate:
    return Candidate.model_validate(
        {
            "candidate_id": "c1",
            "intake_status": "ready",
            "personal_info": {"first_name": "Mina", "last_name": "Example", "location": location},
            "employment": [{"employment_id": "e1", "company": "OldCo", "positions": positions}],
        }
    )


def _position(position_id: str, location: Any) -> dict[str, Any]:
    return {
        "position_id": position_id,
        "title": "Analyst",
        "start_date": "2022-01",
        "end_date": "2023-01",
        "is_current": False,
        "location": location,
        "highlights": ["Built reports"],
    }


def test_header_city_region() -> None:
    """S25-05 happy"""
    candidate = _candidate({"city": "Toronto", "region": "ON", "country": "Canada"}, [])
    facts = select_evidence(candidate, ())
    assert facts.contact is not None
    assert facts.contact.city == "Toronto"
    text = render_resume(facts, ResumeParts(summary="S", positions=()))
    assert "Toronto, ON" in text.splitlines()[1]


def test_position_city_country_without_region() -> None:
    """S25-05 happy/failure: city + country prints country; remote stays Remote"""
    candidate = _candidate(
        {"city": "Toronto", "region": "ON"},
        [_position("p1", {"city": "Warsaw", "country": "Poland"}), _position("p2", "remote")],
    )
    facts = select_evidence(candidate, ())
    by_id = {p.position_id: p for p in facts.positions}
    assert by_id["p1"].location == "Warsaw, Poland"
    assert by_id["p2"].location == "Remote"
    text = render_resume(facts, ResumeParts(summary="S", positions=()))
    assert "Warsaw, Poland" in text
    assert "Remote" in text


def test_format_place_rules() -> None:
    """S25-05 D6 rule table"""
    assert format_place(None, None, None, remote=True) == "Remote"
    assert format_place("Toronto", "ON", "Canada") == "Toronto, ON"
    assert format_place("Warsaw", None, "Poland") == "Warsaw, Poland"
    assert format_place("Warsaw", None, None) == "Warsaw"
    assert format_place(None, "ON", "Canada") is None
    assert format_place(None, None, None) is None
