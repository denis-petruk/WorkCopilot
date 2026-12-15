"""Stage 40 S1: date labels, brief budget and position ids, letter gate (S40-01, S40-02, S40-03)."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date
from typing import Any

from tests.support.gate_fakes import clean_draft, gate_service, letter
from tests.support.tailoring_fakes import _job


def _grounding(**kw: Any) -> Any:
    from job_automation.tailoring.domain.documents import Grounding

    base: dict[str, Any] = {
        "allowed": "",
        "terms": frozenset(),
        "exempt": (),
        "expected": (),
        "company": "Example Corp",
    }
    base.update(kw)
    return Grounding(**base)


def _evidence(highlights: int = 1, length: int = 40, positions: int = 2) -> Any:
    from job_automation.tailoring.domain.documents import EvidencePosition, TailoringFacts

    pos = tuple(
        EvidencePosition(
            position_id=f"pos-{i}", company=f"Co{i}", title=f"Role {i}", dates="2020 – 2021",
            highlights=tuple(f"Result {i}.{j} " + "word " * length for j in range(highlights)),
        )  # fmt: skip
        for i in range(positions)
    )
    return TailoringFacts(header=(), education=(), positions=pos, skills=())


def _brief(evidence: Any) -> Any:
    from job_automation.tailoring.domain.documents import PostingBrief

    return evidence.model_brief(PostingBrief(title="Analyst", company_line="Example Corp"))


# S40-01 dates ---------------------------------------------------------------


def test_year_only_dates_render_verbatim() -> None:
    from job_automation.tailoring.domain.documents import date_label

    assert date_label("2025", False) == "2025"
    assert date_label("2021", False) == "2021"
    assert date_label("2022", False) == "2022"
    assert date_label("2025", True) == "Present"


def test_yyyy_mm_dates_keep_month() -> None:
    from job_automation.tailoring.domain.documents import date_label

    assert date_label("2025-03", False) == "Mar 2025"


# S40-02 brief budget and position ids ---------------------------------------


def test_brief_cap_9000_keeps_two_per_role() -> None:
    brief = _brief(_evidence(highlights=8, length=100, positions=4))
    assert len(brief.facts) <= 9_000
    per_role = Counter(item.position_id for item in brief.items if item.position_id)
    assert set(per_role) == {"P1", "P2", "P3", "P4"}
    assert all(count >= 2 for count in per_role.values())


def test_brief_ids_are_P_labels() -> None:
    brief = _brief(_evidence(highlights=1, length=5, positions=2))
    assert "[P1]" in brief.facts and "[P2]" in brief.facts


def test_position_id_title_at_company_resolves() -> None:
    from job_automation.tailoring.domain.documents import FactBullet, PositionBullets, ResumeParts, ground_bullets

    evidence = _evidence(highlights=1, length=3, positions=1)
    brief = _brief(evidence)
    fact_id = brief.items[0].fact_id
    parts = ResumeParts(
        summary="S",
        positions=(
            PositionBullets(
                position_id="Role 0 at Co0",
                bullets=(FactBullet(fact_id=fact_id, text="Result 0.0 word"),),
            ),
        ),
    )  # fmt: skip
    grounded, reasons = ground_bullets(parts, brief, evidence, _grounding(allowed=evidence.full_text()))
    assert "position_fallback" not in reasons
    assert grounded.positions[0].bullets[0].fact_id == fact_id


def test_position_id_owner_lookup() -> None:
    from job_automation.tailoring.domain.documents import FactBullet, PositionBullets, ResumeParts, ground_bullets

    evidence = _evidence(highlights=1, length=3, positions=1)
    brief = _brief(evidence)
    fact_id = brief.items[0].fact_id
    parts = ResumeParts(
        summary="S",
        positions=(
            PositionBullets(
                position_id="no-such-id",
                bullets=(FactBullet(fact_id=fact_id, text="Result 0.0 word"),),
            ),
        ),
    )  # fmt: skip
    _, reasons = ground_bullets(parts, brief, evidence, _grounding(allowed=evidence.full_text()))
    assert "position_fallback" not in reasons


def test_position_id_unresolvable_still_falls_back() -> None:
    from job_automation.tailoring.domain.documents import FactBullet, PositionBullets, ResumeParts, ground_bullets

    evidence = _evidence(highlights=1, length=3, positions=1)
    brief = _brief(evidence)
    parts = ResumeParts(
        summary="S",
        positions=(PositionBullets(position_id="garbage", bullets=(FactBullet(fact_id="", text="Invented"),)),),
    )  # fmt: skip
    _, reasons = ground_bullets(parts, brief, evidence, _grounding(allowed=evidence.full_text()))
    assert "position_fallback" in reasons


def test_gated_result_carries_facts_dropped_zero(tmp_path: Any) -> None:
    service, _ = gate_service(tmp_path, clean_draft())
    result = asyncio.run(service.gated(_job()))
    assert result.facts_dropped == 0


def test_gated_result_carries_facts_dropped_count(tmp_path: Any) -> None:
    service, llm = gate_service(tmp_path, clean_draft())
    result = asyncio.run(service.gated(_job()))
    assert result.facts_dropped == llm.recorded_requests[0].trace_meta["facts_dropped"]


# S40-03 letter gate ---------------------------------------------------------


def test_letter_200_words_passes() -> None:
    from job_automation.tailoring.domain.documents import check

    flags = check(letter(200), kind="letter", grounding=_grounding())
    assert "letter_length" not in flags


def test_letter_165_words_flags() -> None:
    from job_automation.tailoring.domain.documents import check

    assert "letter_length" in check(letter(165), kind="letter", grounding=_grounding())


def test_letter_length_revision_delta_text() -> None:
    from job_automation.tailoring.domain.documents import letter_delta_feedback

    text = letter_delta_feedback(150, 170, 320)
    assert "150" in text and "+20" in text


def test_unconfirmed_hybrid_claim_blocked() -> None:
    from job_automation.tailoring.domain.documents import check

    flags = check("I can work hybrid from our office.\n\nMore.", kind="letter", grounding=_grounding(posting=""))
    assert "commute_unconfirmed" in flags


def test_commute_claim_grounded_passes() -> None:
    from job_automation.tailoring.domain.documents import check

    grounding = _grounding(posting="This role is hybrid, three days a week in the office.")
    flags = check("I can work hybrid from our office.\n\nMore.", kind="letter", grounding=grounding)
    assert "commute_unconfirmed" not in flags


def test_this_month_in_december_flagged() -> None:
    from job_automation.tailoring.domain.documents import check

    grounding = _grounding(today=date(2026, 12, 15))
    flags = check("I shipped the migration this June.\n\nMore.", kind="letter", grounding=grounding)
    assert "relative_month" in flags


def test_completed_in_june_2026_passes() -> None:
    from job_automation.tailoring.domain.documents import check

    grounding = _grounding(today=date(2026, 12, 15))
    flags = check("I completed the migration in June 2026.\n\nMore.", kind="letter", grounding=grounding)
    assert "relative_month" not in flags


def test_although_my_education_blocked() -> None:
    from job_automation.tailoring.domain.documents import check

    text = "Although my formal education is in math, I build software.\n\nMore."
    flags = check(text, kind="letter", grounding=_grounding())
    assert "gap_admission" in flags


# Fix-batch review-final (F1-F4, F6) -----------------------------------------


def _candidate_with_credentials(credentials: list[dict[str, Any]]) -> Any:
    from job_automation.candidate.domain.models import Candidate

    return Candidate.model_validate(
        {
            "candidate_id": "c1",
            "intake_status": "ready",
            "personal_info": {
                "first_name": "Mina",
                "last_name": "Example",
                "email": "m@example.test",
                "phone_number": "555-0100",
                "location": {"city": "Toronto", "region": "ON"},
            },
            "links": [],
            "employment": [],
            "skills": [],
            "credentials": credentials,
            "education": [],
            "languages": [],
            "projects": [],
        }
    )


def test_cert_year_only_date_is_not_given_a_month() -> None:  # F1, S40-01
    from job_automation.tailoring.domain.documents import select_evidence

    cand = _candidate_with_credentials([{"credential_id": "k1", "name": "AWS SAA", "issuer": "Amazon", "date": "2022"}])
    facts = select_evidence(cand, ("AWS",))  # certs carry a relevance score; only scored ones are kept
    assert [c.date for c in facts.certifications] == ["2022"]
    assert "Jan 2022" not in facts.full_text()


def test_cert_year_month_date_keeps_month() -> None:  # F1, S40-01
    from job_automation.tailoring.domain.documents import select_evidence

    cand = _candidate_with_credentials(
        [{"credential_id": "k2", "name": "PMP", "issuer": "PMI", "date": "2022-03"}]
    )
    facts = select_evidence(cand, ("PMP",))
    assert [c.date for c in facts.certifications] == ["Mar 2022"]


def test_floor_protected_facts_are_not_cut_over_cap() -> None:  # F2, S40-02 / D3
    brief = _brief(_evidence(highlights=2, length=1500, positions=4))
    # Every role holds exactly FACTS_FLOOR_PER_POSITION facts: they are protected, so the brief may exceed the cap.
    assert len(brief.items) == 8
    assert brief.facts_dropped == 0
    assert len(brief.facts) > 9_000


def test_past_tense_relocation_is_not_a_commute_claim() -> None:  # F3, S40-03
    from job_automation.tailoring.domain.documents import check

    text = "I relocated to Berlin in 2019 to study.\n\nMore."
    assert "commute_unconfirmed" not in check(text, kind="letter", grounding=_grounding(posting=""))


def test_unrelated_commute_word_is_not_a_commute_claim() -> None:  # F3, S40-03
    from job_automation.tailoring.domain.documents import check

    text = "My commute taught me to plan my reading.\n\nMore."
    assert "commute_unconfirmed" not in check(text, kind="letter", grounding=_grounding(posting=""))


def test_remotely_claim_unconfirmed_is_blocked() -> None:  # F3, S40-03
    from job_automation.tailoring.domain.documents import check

    text = "I can work remotely from anywhere.\n\nMore."
    flags = check(text, kind="letter", grounding=_grounding(posting="Python analyst role in Toronto."))
    assert "commute_unconfirmed" in flags


def test_remotely_claim_grounded_by_remote_posting_passes() -> None:  # F3, S40-03
    from job_automation.tailoring.domain.documents import check

    text = "I can work remotely from anywhere.\n\nMore."
    flags = check(text, kind="letter", grounding=_grounding(posting="Fully remote team."))
    assert "commute_unconfirmed" not in flags


def test_hybrid_claim_blocked_when_posting_says_remote() -> None:  # F3, S40-03 (same work mode only)
    from job_automation.tailoring.domain.documents import check

    text = "I can work hybrid from our office.\n\nMore."
    flags = check(text, kind="letter", grounding=_grounding(posting="Fully remote team."))
    assert "commute_unconfirmed" in flags


def test_writer_letter_rule_matches_letter_band() -> None:  # F4, S40-03
    from job_automation.infrastructure.llm.tailoring import _RULES
    from job_automation.tailoring.domain.documents import LETTER_WORDS

    assert "240-310" not in _RULES
    assert f"{LETTER_WORDS[0]}-{LETTER_WORDS[1]} words" in _RULES


def test_date_mismatch_grounding_unchanged() -> None:  # F6, design test plan S40-01
    from job_automation.tailoring.domain.documents import DatedEntity, Grounding, check

    coop = DatedEntity("Software Engineer Co-op", "Acme Corp", ("co-op",), date(2026, 5, 1), date(2026, 8, 1))
    grounding = Grounding(
        allowed="Acme Corp Python Tableau", terms=frozenset(), exempt=(), expected=(), company="Zed", positions=(coop,)
    )
    assert "date_mismatch" in check("My co-op term runs until December 2026.", kind="letter", grounding=grounding)
    assert "date_mismatch" not in check("My co-op runs through August 2026.", kind="letter", grounding=grounding)
