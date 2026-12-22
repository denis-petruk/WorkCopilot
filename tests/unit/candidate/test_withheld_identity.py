"""``load``: the model reads the résumé without the name or profile links; code puts them back (synthetic)."""

from __future__ import annotations

import pytest

from job_automation.candidate.domain.extraction import name_from_source
from job_automation.candidate.domain.identity import restore_links, withhold_identity
from job_automation.candidate.domain.intake import ExtractedLink, ExtractedProject, ExtractedResume
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii, sanitize_redacted_values
from job_automation.shared.egress import mask
from job_automation.shared.errors import CandidateInvariantError

_SOURCE = """Zephyrine Quillfeather | Software Developer
zq.synthetic@example.test | 416-555-0147
linkedin.com/in/zq-synthetic-profile | https://github.com/zqcodes | zq-example.dev

Summary
Node.js and ASP.NET developer. Zephyrine shipped services.

Experience
Software Developer, Example Corp (2021 - 2024)
- Built https://github.com/zqcodes/widget

Education
University of Testland, 2019
"""


def test_name_and_links_are_withheld_and_nothing_else() -> None:
    local = extract_and_scrub_local_pii(_SOURCE)
    held = withhold_identity(_SOURCE, local)
    folded = held.text.casefold()
    for private in ("zephyrine", "quillfeather", "zq-synthetic", "zqcodes", "zq-example", "555-0147", "@"):
        assert private not in folded
    for kept in ("Node.js", "ASP.NET", "Example Corp", "Software Developer", "2021 - 2024", "University of Testland"):
        assert kept in held.text
    assert mask(held.text, held.identifiers)[1] == {}  # the egress guard has nothing left to do


def test_code_restores_project_links_and_adds_the_header_links() -> None:
    held = withhold_identity(_SOURCE, extract_and_scrub_local_pii(_SOURCE))
    token = next(t for t, url in held.urls if url.endswith("/widget"))
    assert token in held.text
    model = ExtractedResume(projects=[ExtractedProject(name="Widget", links=[ExtractedLink(type="repo", url=token)])])
    restored = restore_links(model, held)
    assert restored.projects and restored.projects[0].links
    assert restored.projects[0].links[0].url == "https://github.com/zqcodes/widget"
    assert [(link.type, link.url) for link in restored.links or []] == [
        ("LinkedIn", "linkedin.com/in/zq-synthetic-profile"),
        ("GitHub", "https://github.com/zqcodes"),
        ("Website", "zq-example.dev"),
    ]


_HEADER = """Mireille Okonkwo-Vasquez
48 Larkspur Quay, Unit 1207
Toronto, ON M6H 9Z9

Summary
Developer in Toronto building agent services.

Experience
Software Developer, Example Corp (2021 - 2024)
"""


def test_the_contact_header_is_not_sent_and_code_reads_the_address() -> None:
    held = withhold_identity(_HEADER, extract_and_scrub_local_pii(_HEADER))
    assert held.text.startswith("Summary\n")
    for private in ("Larkspur", "M6H", "1207", "Mireille"):
        assert private not in held.text
    found = held.local
    assert (found.street, found.unit, found.city, found.region, found.country) == (
        "48 Larkspur Quay", "1207", "Toronto", "ON", "Canada",
    )  # fmt: skip


def test_a_resume_with_no_heading_and_no_name_is_not_sent() -> None:
    text = "python developer\n48 Larkspur Quay\nbuilt services for years"
    with pytest.raises(CandidateInvariantError, match="candidate:name_not_found_locally"):
        withhold_identity(text, extract_and_scrub_local_pii(text))


def test_a_placeholder_returned_by_the_model_is_dropped_from_the_profile() -> None:
    assert sanitize_redacted_values({"first_name": "[NAME]", "professional_summary": "I am [HANDLE]."}) == {
        "professional_summary": "I am ."
    }


def test_a_heading_or_job_title_is_not_taken_for_a_name() -> None:
    for text in ("Software Developer\n", "Professional Summary\n", "Curriculum Vitae\n"):
        assert name_from_source(text) is None
    assert name_from_source("Zephyrine Quillfeather | Toronto\n") == ("Zephyrine", "Quillfeather")
    text = "zq\nSoftware Developer\n\nExperience\nBuilt things.\n"
    held = withhold_identity(text, extract_and_scrub_local_pii(text))
    assert held.identifiers.names == ()
