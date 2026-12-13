from __future__ import annotations

from datetime import date

from job_automation.candidate.domain.models import Candidate, Employment, Position
from job_automation.skills.domain.models import CandidateSkill
from job_automation.tailoring.domain.documents import (
    MAX_SKILLS,
    CredentialStatus,
    EvidencePosition,
    FactBullet,
    Grounding,
    PositionBullets,
    PostingBrief,
    ResumeParts,
    TailoringFacts,
    check,
    context_block,
    count_dropped_bullets,
    drop_unsupported,
    ground_bullets,
    profile_text,
)

TODAY = date(2026, 12, 12)


def _facts(education: tuple[str, ...]) -> TailoringFacts:
    return TailoringFacts(header=(), education=education, positions=(), skills=())


def test_credential_status_expected_vs_past() -> None:  # TW-02
    facts = _facts(("MSc, Data Science, Uni (expected 2027-05)", "BSc, CS, Old Uni (2019-06)"))

    statuses = {s.name: s for s in facts.credential_status(TODAY)}

    assert statuses["MSc, Data Science, Uni"] == CredentialStatus(
        name="MSc, Data Science, Uni", end="2027-05", expected=True
    )
    assert statuses["BSc, CS, Old Uni"] == CredentialStatus(name="BSc, CS, Old Uni", end="2019-06", expected=False)


def test_context_block_drops_whole_items() -> None:  # TW-05
    creds = tuple(
        CredentialStatus(
            name=f"Certificate programme number {i} in advanced applied analytics", end="2019-06", expected=False
        )
        for i in range(10)
    )

    text = context_block(TODAY, creds)

    assert len(text) <= 200
    lines = text.splitlines()
    assert lines[0] == "Date: 2026-12-12"
    assert 2 <= len(lines) < 11
    for index, line in enumerate(lines[1:]):
        assert line.startswith(f"- Certificate programme number {index} in advanced applied analytics: completed")
        assert line.endswith("ended 2019-06")


def _g(allowed: str = "Built APIs with Python. Cut latency 40%.", **kw: object) -> Grounding:
    base: dict[str, object] = {
        "allowed": allowed, "terms": frozenset(), "exempt": (), "expected": (), "company": "Acme",
    }  # fmt: skip
    return Grounding(**{**base, **kw})  # type: ignore[arg-type]


def test_check_rejects_posting_only_number_and_term() -> None:  # TW-03
    g = _g(terms=frozenset({"Kafka"}))

    flags = check("Cut costs 90% using Kubernetes.", kind="resume", grounding=g)
    assert "unsupported_number" in flags and "unsupported_tech" in flags
    assert "unsupported_tech" in check("Streamed events with Kafka.", kind="resume", grounding=g)


def test_tech_in_facts_and_posting_kept() -> None:  # TW-01
    g = _g(terms=frozenset({"Python"}))
    assert check("Built APIs with Python, cut latency 40%.", kind="resume", grounding=g) == ()


def test_title_and_company_exempt() -> None:  # TW-01
    g = _g(exempt=("Kubernetes Platform 2 Engineer", "Docker Labs"))

    assert check("Applying as Kubernetes Platform 2 Engineer at Docker Labs.", kind="resume", grounding=g) == ()


def test_status_mismatch_expected_credential() -> None:  # TW-02
    cred = CredentialStatus(name="MSc, Data Science, Uni", end="2027-05", expected=True)
    g = _g(expected=(cred,))

    assert "status_mismatch" in check("I completed my MSc.", kind="resume", grounding=g)
    assert "status_mismatch" not in check("I am studying for my MSc.", kind="resume", grounding=g)


def test_letter_shape_flagged() -> None:  # TW-06
    para = "Acme fits my work."
    good = "\n\n".join([para, "Second.", "Third.", para])

    assert "letter_shape" not in check(good, kind="letter", grounding=_g())
    assert "letter_shape" in check("\n\n".join([para, "Second.", para]), kind="letter", grounding=_g())
    assert "letter_shape" in check("\n\n".join([para, "B.", "C.", "Close."]), kind="letter", grounding=_g())


def test_drop_removes_only_flagged_sentences() -> None:  # TW-01
    g = _g()
    text = "Built APIs with Python. Kubernetes runs our stack. Cut latency 40%."

    cleaned, flags = drop_unsupported(text, g)

    assert cleaned == "Built APIs with Python. Cut latency 40%."
    assert flags == ("unsupported_tech",)


def test_drop_completed_expected_credential() -> None:  # TW-02
    cred = CredentialStatus(name="MSc, Data Science, Uni", end="2027-05", expected=True)
    g = _g(expected=(cred,))

    cleaned, flags = drop_unsupported("Built APIs with Python. I completed my MSc.", g)

    assert cleaned == "Built APIs with Python."
    assert flags == ("status_mismatch",)


def test_completed_past_credential_kept() -> None:  # TW-02
    cred = CredentialStatus(name="BSc, Computing, Uni", end="2019-06", expected=False)
    g = _g(allowed="Built APIs with Python. BSc 2019.", expected=(cred,))
    text = "I completed my BSc in 2019."

    assert drop_unsupported(text, g) == (text, ())


def test_drop_emptied_paragraph_then_letter_shape() -> None:  # TW-06
    g = _g()
    letter = "\n\n".join(["Acme fits my work.", "Second.", "Third.", "Kubernetes at Acme."])

    cleaned, flags = drop_unsupported(letter, g)

    assert "unsupported_tech" in flags
    assert cleaned == "\n\n".join(["Acme fits my work.", "Second.", "Third."])
    assert "letter_shape" in check(cleaned, kind="letter", grounding=g)


def _bullet_facts() -> TailoringFacts:
    pos = EvidencePosition(
        position_id="p1", company="Acme", title="Dev", dates="2020",
        highlights=("Built APIs with Python", "Cut latency 40% using Redis"),
    )  # fmt: skip
    return TailoringFacts(header=(), education=(), positions=(pos,), skills=())


def _parts(*bullets: FactBullet) -> ResumeParts:
    return ResumeParts(summary="S", positions=(PositionBullets(position_id="p1", bullets=bullets),))


def _brief(facts: TailoringFacts):  # type: ignore[no-untyped-def]
    return facts.model_brief(PostingBrief(title="Dev", company_line="Acme"))


def test_unknown_fact_id_bullet_dropped() -> None:  # TW-04
    facts = _bullet_facts()
    parts = _parts(
        FactBullet(fact_id="F2", text="Cut latency 40% using Redis"),
        FactBullet(fact_id="F9", text="Built APIs with Python"),
        FactBullet(fact_id="F1", text="Built APIs with Python and Kafka"),
    )

    out, reasons = ground_bullets(parts, _brief(facts), facts, _g())

    assert [b.fact_id for b in out.positions[0].bullets] == ["F2"]
    assert reasons == ("bullet_dropped", "bullet_dropped")

    posting = _g(terms=frozenset({"Zebrafish"}))
    out, reasons = ground_bullets(
        _parts(FactBullet(fact_id="F1", text="Built APIs with Python and Zebrafish")), _brief(facts), facts, posting
    )
    assert out.positions[0].bullets[0].text == "Built APIs with Python"
    assert reasons == ("bullet_dropped", "position_fallback")


def test_empty_position_falls_back_to_top_fact() -> None:  # TW-04
    facts = _bullet_facts()

    out, reasons = ground_bullets(_parts(FactBullet(fact_id="F9", text="x")), _brief(facts), facts, _g())

    assert out.positions[0].bullets == (FactBullet(fact_id="F1", text="Built APIs with Python"),)
    assert reasons == ("bullet_dropped", "position_fallback")


def test_brief_missing_all_positions_fallback() -> None:  # TW-04
    facts = _bullet_facts()

    out, reasons = ground_bullets(_parts(FactBullet(fact_id="F1", text="Built APIs with Python")), None, facts, _g())

    assert [b.text for b in out.positions[0].bullets] == ["Built APIs with Python"]
    assert "position_fallback" in reasons


def test_availability_sentence_survives_drop() -> None:  # TW-01
    g = _g()
    text = "Built APIs with Python. I can start from January."

    assert drop_unsupported(text, g) == (text, ())


def _two_position_facts(first: tuple[str, ...], second: tuple[str, ...]) -> TailoringFacts:
    p1 = EvidencePosition(position_id="p1", company="Acme", title="Dev", dates="2020", highlights=first)
    p2 = EvidencePosition(position_id="p2", company="Beta", title="Dev", dates="2021", highlights=second)
    return TailoringFacts(header=(), education=(), positions=(p1, p2), skills=())


def test_bullet_alias_of_fact_tool_kept() -> None:  # S29-05
    facts = _two_position_facts(("Built reports with SQLite",), ())
    parts = _parts(FactBullet(fact_id="F1", text="Built SQL reports"))
    kin = {"sqlite": frozenset({"sqlite", "sql"})}

    out, reasons = ground_bullets(parts, _brief(facts), facts, _g(kin=kin))

    assert [b.text for b in out.positions[0].bullets] == ["Built SQL reports"]
    assert "bullet_dropped" not in reasons
    assert count_dropped_bullets(parts, _brief(facts), facts, _g(kin=kin)) == 0


def test_bullet_invented_number_or_foreign_fact_dropped() -> None:  # S29-05
    facts = _two_position_facts(("Built reports with SQLite", "Cut latency with Redis"), ("Ran audits",))
    brief = _brief(facts)
    parts = _parts(
        FactBullet(fact_id="F2", text="Cut latency 40% with Redis"),
        FactBullet(fact_id="F3", text="Ran audits"),
        FactBullet(fact_id="F1", text="Built SQL reports"),
    )
    grounding = _g()

    out, reasons = ground_bullets(parts, brief, facts, grounding)

    assert count_dropped_bullets(parts, brief, facts, grounding) == 3
    assert reasons.count("bullet_dropped") == 3
    assert set(reasons) == {"bullet_dropped", "position_fallback"}
    assert [b.fact_id for b in out.positions[0].bullets] == ["F1"]


def test_profile_text_covers_unselected_facts() -> None:  # S29-04
    employment = [
        Employment(
            employment_id=f"e{i}",
            company=f"Co{i}",
            positions=[Position(position_id=f"p{i}", title=f"Role{i}", highlights=[f"Highlight number {i}"])],
        )
        for i in range(5)
    ]
    skills = [CandidateSkill(candidate_skill_id=f"s{i}", name=f"Skill{i}") for i in range(MAX_SKILLS + 2)]
    candidate = Candidate(candidate_id="c1", employment=employment, skills=skills, professional_summary="Data person")

    text = profile_text(candidate)

    assert "Highlight number 4" in text and "Co4" in text and "Role4" in text
    assert f"Skill{MAX_SKILLS + 1}" in text
    assert "Data person" in text
