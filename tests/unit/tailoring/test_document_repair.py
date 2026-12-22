"""Code repairs what the writer got wrong: repeats, filler, short letters and dropped résumé bullets."""

from __future__ import annotations

import dataclasses

import pytest

from job_automation.tailoring.domain.documents import (
    LETTER_WORDS,
    BriefFact,
    EvidencePosition,
    EvidenceProject,
    FactBullet,
    Grounding,
    ModelBrief,
    PositionBullets,
    ResumeParts,
    TailoringFacts,
    bullet_supported,
    check,
    ground_bullets,
    render_resume,
    tools_in,
)
from job_automation.tailoring.domain.repair import assemble_letter, repair_summary

HIGHLIGHTS = (
    "Built a retrieval assistant with Python and FastAPI used by 30 support staff",
    "Moved services to Docker on AWS and cut deploy time from 40 to 8 minutes",
    "Wrote pytest suites for a billing API in Python",
    "Added SQL reports to PostgreSQL used by the finance team",
)
FACTS = TailoringFacts(
    header=(), education=(), skills=("Python",),
    positions=(EvidencePosition(position_id="p1", title="Developer", company="Northwind Ledger", dates="2024",
                                highlights=HIGHLIGHTS),),
)  # fmt: skip
GROUNDING = Grounding(
    allowed=FACTS.full_text(), terms=frozenset(), exempt=("Harbor Labs", "Engineer"), expected=(),
    company="Harbor Labs",
)  # fmt: skip
BODY = (
    "In my current role as Developer at Northwind Ledger, I built a retrieval assistant with Python and FastAPI "
    "that 30 support staff use.\n\n"
    "At Northwind Ledger I also moved services to Docker on AWS and cut deploy time from 40 to 8 minutes.\n\n"
    "I wrote pytest suites for a billing API in Python. I also added SQL reports to PostgreSQL that the finance "
    "team uses."
)


def _letter(text: str, grounding: Grounding = GROUNDING) -> tuple[str, tuple[str, ...]]:
    return assemble_letter(text, grounding, FACTS, title="Engineer")


def test_code_writes_the_opening_and_closing_in_four_paragraphs() -> None:
    text, flags = _letter(BODY)
    paragraphs = text.split("\n\n")
    assert len(paragraphs) == 4 and not flags
    assert paragraphs[0].startswith("I am applying for the Engineer role at Harbor Labs.")
    assert "Harbor Labs" in paragraphs[-1]
    assert check(text, kind="letter", grounding=GROUNDING) == ()


def test_a_repeated_letter_is_said_once() -> None:
    opener = "I am applying for the Engineer role at Harbor Labs."
    text, _ = _letter(f"{opener}\n\n{BODY}\n\n{opener}\n\n{BODY}")
    assert text.count(opener) == 1
    assert text.count("cut deploy time from 40 to 8 minutes") == 1


def test_a_fact_restated_in_other_words_is_dropped() -> None:
    again = "I also migrated services to Docker on AWS, cutting deploy time from 40 minutes to 8."
    text, _ = _letter(f"{BODY}\n\n{again}")
    assert "migrated" not in text


def test_filler_tails_and_gap_admissions_are_removed() -> None:
    noisy = BODY.replace(
        "used by 30", "30"
    ).replace("support staff use.", "support staff use, demonstrating my ability to ship reliable services.")
    text, flags = _letter(noisy + " Although my background is small, I learn fast.")
    assert "demonstrating" not in text and "Although" not in text
    assert "support staff use." in text and not flags


def test_an_unsupported_sentence_is_dropped_and_still_reported() -> None:
    text, flags = _letter(BODY + " I ran Kubernetes clusters for 9 years.")
    assert "Kubernetes" not in text and "unsupported_number" in flags


def test_a_short_real_letter_is_completed_with_confirmed_facts_verbatim() -> None:
    short = (
        "I built a retrieval assistant with Python and FastAPI that 30 support staff use. I moved services to Docker "
        "on AWS and cut deploy time from 40 to 8 minutes, so releases became routine work for the team."
    )
    text, _ = _letter(short)
    assert len(text.split()) >= LETTER_WORDS[0]
    assert "At Northwind Ledger, I also wrote pytest suites for a billing API in Python." in text
    assert "At Northwind Ledger, I also added SQL reports to PostgreSQL used by the finance team." in text


@pytest.mark.parametrize("text", ["Too short.", "I would love this job."])
def test_a_letter_the_model_did_not_write_is_not_filled_in(text: str) -> None:
    out, _ = _letter(text)
    assert len(out.split()) < LETTER_WORDS[0] and "Northwind" not in out


def test_a_long_letter_is_cut_at_sentence_ends() -> None:
    filler = " ".join(f"Item {word} of the daily work was mine to look after and to keep in good order for people."
                      for word in "abcdefghijklmnopqrstuvwxyz")  # fmt: skip
    text, _ = _letter(BODY + "\n\n" + filler)
    assert len(text.split()) <= LETTER_WORDS[1] and text.endswith(".")


def test_summary_loses_application_sentences_first_person_and_inventions() -> None:
    summary = (
        "I am applying for the Engineer role at Harbor Labs. I built a retrieval assistant with Python. "
        "Ran Kubernetes for 9 years."
    )
    assert repair_summary(summary, GROUNDING, fallback="") == "Built a retrieval assistant with Python."
    assert repair_summary("Ran Kubernetes.", GROUNDING, fallback="Python developer.") == "Python developer."


FACT = "Ran Kubernetes and JavaScript builds, cutting failures 45%"


@pytest.mark.parametrize(
    "rewrite",
    ["Ran k8s and JS builds, cutting failures 45 percent", "Cut build failures by 45% across the builds"],
)
def test_aliases_percent_and_untooled_rewrites_are_supported(rewrite: str) -> None:
    fact = BriefFact(fact_id="F1", position_id="P1", text=FACT)
    grounding = Grounding(allowed=FACT, terms=frozenset(), exempt=(), expected=(), company="")
    assert bullet_supported(FactBullet(fact_id="F1", text=rewrite), fact, True, grounding)


def test_a_rewrite_about_something_else_is_not_supported() -> None:
    fact = BriefFact(fact_id="F1", position_id="P1", text=FACT)
    grounding = Grounding(allowed=FACT, terms=frozenset(), exempt=(), expected=(), company="")
    bullet = FactBullet(fact_id="F1", text="Led a team of engineers and owned hiring")
    assert not bullet_supported(bullet, fact, True, grounding)


def test_go_is_a_tool_only_as_the_capitalised_language() -> None:
    assert not tools_in("Helped teams go to market")
    assert not tools_in("Planned the Go-to-market launch")
    assert tools_in("Wrote services in Go") == {"go"}


def test_a_bad_rewrite_keeps_the_true_fact_and_unused_facts_fill_the_role() -> None:
    brief = ModelBrief(
        posting="", facts="", fact_ids=("F1",), dropped=0,
        items=(BriefFact(fact_id="F1", position_id="P1", text=HIGHLIGHTS[0]),),
        positions=(("P1", "p1", "Developer at Northwind Ledger"),),
    )  # fmt: skip
    parts = ResumeParts(
        summary="", positions=(PositionBullets(position_id="P1", bullets=(
            FactBullet(fact_id="F1", text="Built a retrieval assistant with Kafka"),)),),
    )  # fmt: skip
    grounded, reasons = ground_bullets(parts, brief, FACTS, GROUNDING)
    assert tuple(b.text for b in grounded.positions[0].bullets) == HIGHLIGHTS
    assert reasons == ("bullet_dropped",)


def test_resume_omits_an_empty_summary_and_prints_readable_education_dates() -> None:
    facts = FACTS.model_copy(update={"education": ("BSc, Lakeshore University (2023-04)",)})
    text = render_resume(facts, ResumeParts(summary="", positions=()))
    assert "## Summary" not in text and "Lakeshore University (Apr 2023)" in text


@pytest.mark.parametrize(
    "tail",
    [", reducing manual processing time", ", which tracks stock levels and generates reports",
     " to reduce cycle times", " to resolve queries faster"],
)  # fmt: skip
def test_an_outcome_the_facts_do_not_state_is_cut_from_letter_and_bullet(tail: str) -> None:
    text, _ = _letter(BODY.replace("support staff use.", f"support staff use{tail}."))
    assert "support staff use." in text
    brief = ModelBrief(
        posting="", facts="", fact_ids=("F1",), dropped=0,
        items=(BriefFact(fact_id="F1", position_id="P1", text=HIGHLIGHTS[0]),),
    )  # fmt: skip
    parts = ResumeParts(summary="", positions=(PositionBullets(position_id="P1", bullets=(
        FactBullet(fact_id="F1", text=HIGHLIGHTS[0] + tail),)),))  # fmt: skip
    grounded, _ = ground_bullets(parts, brief, FACTS, GROUNDING)
    assert grounded.positions[0].bullets[0].text == HIGHLIGHTS[0]


def test_a_supported_outcome_and_a_list_are_not_cut() -> None:
    supported = "I moved services to Docker on AWS, cutting deploy time from 40 to 8 minutes."
    listed = "My current work includes Python, pytest, and SQL reports."
    body = "\n\n".join(p for p in BODY.split("\n\n") if "Docker" not in p)
    text, _ = _letter(f"{body}\n\n{supported} {listed}")
    assert supported in text and listed in text


@pytest.mark.parametrize(
    "claim",
    [
        "I am legally authorized to work in Canada and ready to start on your team.",
        "I do not need visa sponsorship for this work.",
        "I have over nine years of experience with these services.",
        "I thrive in a fast-paced marketing environment with clear goals.",
        "That work complements the campaign needs of this role.",
    ],
)
def test_legal_answers_invented_years_and_filler_never_reach_the_letter(claim: str) -> None:
    text, _ = _letter(f"{BODY}\n\n{claim}")
    assert claim not in text
    assert claim not in repair_summary(f"Built services in Python. {claim}", GROUNDING, fallback="")


def test_a_summary_does_not_repeat_a_bullet() -> None:
    summary = f"{HIGHLIGHTS[0]}. Developer in Python."
    assert repair_summary(summary, GROUNDING, fallback="", bullets=HIGHLIGHTS) == "Developer in Python."
    assert repair_summary(f"{HIGHLIGHTS[0]}.", GROUNDING, fallback="Python developer.", bullets=HIGHLIGHTS) == (
        "Python developer."
    )


def test_project_and_skills_complete_a_letter_whose_job_facts_are_all_said() -> None:
    facts = FACTS.model_copy(update={
        "positions": (FACTS.positions[0].model_copy(update={"highlights": HIGHLIGHTS[:2]}),),
        "projects": (EvidenceProject(name="Shelfwise", highlights=("A stock app with automated tests",)),),
        "skills": ("Python", "Git", "Linux"),
    })  # fmt: skip
    grounding = Grounding(
        allowed=facts.full_text(), terms=frozenset(), exempt=("Harbor Labs", "Engineer"), expected=(),
        company="Harbor Labs", asks=("Git", "Linux"),
    )  # fmt: skip
    body = (
        "I built a retrieval assistant with Python and FastAPI that 30 support staff use every working day.\n\n"
        "I moved services to Docker on AWS and cut deploy time from 40 to 8 "
        "minutes, so every release now takes the team far less waiting."
    )
    text, _ = assemble_letter(body, grounding, facts, title="Engineer")
    assert "My own project, Shelfwise, is a stock app with automated tests." in text
    assert "My skills also include Git and Linux." in text


@pytest.mark.parametrize(
    "sentence",
    [
        "I am skilled in Python and FastAPI for services.",
        "I am comfortable working in a hybrid office environment.",
        "I am available to discuss how Python can help you.",
    ],
)
def test_skill_recitals_and_arrangement_claims_are_dropped(sentence: str) -> None:
    grounding = Grounding(
        allowed=GROUNDING.allowed, terms=frozenset(), exempt=GROUNDING.exempt, expected=(), company="Harbor Labs",
        posting="This role is hybrid.",
    )  # fmt: skip
    text, _ = _letter(f"{BODY}\n\n{sentence}", grounding)
    assert sentence not in text


def test_a_summary_sentence_contained_in_a_bullet_is_dropped() -> None:
    summary = "Built a retrieval assistant with Python and FastAPI at Northwind."
    assert repair_summary(summary, GROUNDING, fallback="Python developer.", bullets=HIGHLIGHTS) == "Python developer."


def test_boasts_vague_goals_and_the_job_title_as_a_skill_are_left_out() -> None:
    summary = "Proven ability to build reporting frameworks."
    assert repair_summary(summary, GROUNDING, fallback="Python developer.") == "Python developer."
    facts = FACTS.model_copy(update={"skills": ("Developer", "Git", "Linux")})
    grounding = Grounding(
        allowed=facts.full_text(), terms=frozenset(), exempt=GROUNDING.exempt, expected=(), company="Harbor Labs"
    )
    body = (
        "I built a retrieval assistant with Python and FastAPI used by 30 support staff to support conversion goals."
        "\n\nI moved services to Docker on AWS and cut deploy time from 40 to 8 minutes. I wrote pytest suites for a "
        "billing API in Python. I added SQL reports to PostgreSQL used by the finance team."
    )
    text, _ = assemble_letter(body, grounding, facts, title="Engineer")
    assert "conversion" not in text and "include Developer" not in text


def test_maintaining_something_is_not_designing_it() -> None:
    grounding = Grounding(
        allowed="Maintained REST endpoints and Git based review", terms=frozenset(), exempt=(), expected=(), company=""
    )
    assert "ownership_mismatch" in check("I designed REST endpoints.", kind="letter", grounding=grounding)
    assert "ownership_mismatch" not in check("I maintained REST endpoints.", kind="letter", grounding=grounding)


def test_bullet_voice_is_put_back_into_first_person() -> None:
    body = "\n\n".join(f"{h}." for h in HIGHLIGHTS)
    text, _ = _letter(body)
    assert "I built a retrieval assistant" in text and "I moved services" in text


def test_filler_goes_one_sentence_at_a_time_and_education_completes_a_thin_letter() -> None:
    facts = FACTS.model_copy(update={
        "positions": (FACTS.positions[0].model_copy(update={"highlights": HIGHLIGHTS[:2]}),),
        "education": ("Bachelor of Arts, Communications, Cedar Coast College (2022-05)",),
    })  # fmt: skip
    grounding = Grounding(
        allowed=facts.full_text(), terms=frozenset(), exempt=("Harbor Labs", "Engineer"), expected=(),
        company="Harbor Labs",
    )  # fmt: skip
    body = (
        "I built a retrieval assistant with Python and FastAPI that 30 support staff use every working day. I moved "
        "services to Docker on AWS and cut deploy time from 40 to 8 minutes for the team.\n\n"
        "My background includes careful work. These experiences have prepared me."
    )
    text, _ = assemble_letter(body, grounding, facts, title="Engineer")
    assert "My education includes a Bachelor of Arts, Communications, Cedar Coast College." in text
    assert "These experiences" not in text


@pytest.mark.parametrize(
    ("invented", "kept"),
    [
        ("I built reporting dashboards in PostgreSQL used by the finance team.",
         "I added SQL reports to PostgreSQL used by the finance team."),
        ("I wrote pytest suites for a billing API in Python, ensuring reliable releases.",
         "I wrote pytest suites for a billing API in Python."),
        ("I built a retrieval assistant with Python and FastAPI used by thousands of staff.",
         "I built a retrieval assistant with Python and FastAPI used by 30 support staff."),
    ],
)  # fmt: skip
def test_a_soft_invention_becomes_the_confirmed_fact(invented: str, kept: str) -> None:
    others = "\n\n".join(s for s in BODY.split("\n\n") if not set(kept.split()[2:5]) <= set(s.split()))
    text, _ = _letter(f"{others}\n\n{invented}")
    assert invented not in text and kept.removeprefix("I ")[1:] in text
    assert "dashboards" not in text and "thousands" not in text and "reliable" not in text


@pytest.mark.parametrize(
    "claim",
    ["Proven ability to build services.", "These experiences have prepared me.", "I deliver robust AI-powered tools."],
)
def test_a_generic_claim_is_dropped(claim: str) -> None:
    text, _ = _letter(f"{BODY}\n\n{claim}")
    assert claim not in text
    assert claim not in repair_summary(f"Built services. {claim}", GROUNDING, fallback="")


def test_a_letter_of_inventions_is_not_sent_as_written() -> None:
    text, _ = _letter(" ".join(["I champion bold transformation across visionary enterprises everywhere."] * 8))
    assert text == ""


def test_the_letter_names_what_the_posting_asks_beside_the_matching_fact() -> None:
    text, _ = _letter(BODY, dataclasses.replace(GROUNDING, asks=("Docker", "Kafka", "PostgreSQL")))
    assert "You ask for Docker: at Northwind Ledger I also moved services to Docker on AWS" in text
    assert "You also ask for PostgreSQL: I also added SQL reports" in text
    assert "Kafka" not in text


def test_thousands_are_separated_and_the_closing_varies_without_changing_between_runs() -> None:
    facts = FACTS.model_copy(update={"positions": (FACTS.positions[0].model_copy(
        update={"highlights": ("Ran email campaigns for 12000 subscribers since 2024", *HIGHLIGHTS)}),)})  # fmt: skip
    grounding = dataclasses.replace(GROUNDING, allowed=facts.full_text())
    body = BODY + " I ran email campaigns for 12000 subscribers since 2024."
    text, _ = assemble_letter(body, grounding, facts, title="Engineer")
    assert "12,000 subscribers since 2024" in text
    closings = {
        assemble_letter(BODY, dataclasses.replace(GROUNDING, company=f"Harbor {i}"), FACTS, title="Engineer")[0]
        .rsplit("\n\n", 1)[1].replace(f"Harbor {i}", "X")
        for i in range(20)
    }  # fmt: skip
    assert len(closings) > 1 and _letter(BODY) == _letter(BODY)


def test_skills_are_only_listed_when_the_posting_asks_for_them() -> None:
    facts = FACTS.model_copy(update={"skills": ("Git", "Linux"), "positions": (
        FACTS.positions[0].model_copy(update={"highlights": HIGHLIGHTS[:2]}),)})  # fmt: skip
    grounding = dataclasses.replace(GROUNDING, allowed=facts.full_text())
    body = "\n\n".join(BODY.split("\n\n")[:2])
    assert "My skills also include" not in assemble_letter(body, grounding, facts, title="Engineer")[0]
    asked = dataclasses.replace(grounding, asks=("Linux",))
    assert "My skills also include Linux." in assemble_letter(body, asked, facts, title="Engineer")[0]


def test_a_bullet_with_an_added_object_becomes_the_fact() -> None:
    fact = BriefFact(fact_id="F1", position_id="P1", text=HIGHLIGHTS[3])
    bullet = FactBullet(fact_id="F1", text="Added SQL reporting dashboards to PostgreSQL used by the finance team")
    assert not bullet_supported(bullet, fact, True, GROUNDING)


def test_a_sentence_joining_a_told_fact_to_a_new_one_keeps_only_the_new_one() -> None:
    body = f"{HIGHLIGHTS[0]}. {HIGHLIGHTS[2]}. {HIGHLIGHTS[0]}, and {HIGHLIGHTS[1][0].lower()}{HIGHLIGHTS[1][1:]}."
    text, _ = _letter(body)
    assert text.count("retrieval assistant") == 1 and text.count("Moved services".lower()[1:]) == 1


def test_a_plural_the_profile_does_not_hold_is_a_bigger_claim() -> None:
    body = BODY.replace("for a billing API", "for billing APIs").replace("the finance team", "finance teams")
    text, _ = _letter(body)
    assert "billing APIs" not in text and "finance teams" not in text


def test_also_follows_the_first_requirement_and_asked_skills_are_said_once() -> None:
    facts = FACTS.model_copy(update={"skills": ("Python", "Docker")})
    grounding = dataclasses.replace(GROUNDING, allowed=facts.full_text(), asks=("PostgreSQL", "Docker"))
    text, _ = assemble_letter(BODY, grounding, facts, title="Engineer")
    assert text.index("You ask for Docker") < text.index("You also ask for PostgreSQL")
    assert "My skills also include" not in text


def test_a_fragment_is_not_printed() -> None:
    text, _ = _letter(f"{BODY} My Python developer role.")
    assert "My Python developer role." not in text
