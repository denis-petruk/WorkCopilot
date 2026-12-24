"""``load``: the model reads the résumé without the name or profile links; code puts them back (synthetic)."""

from __future__ import annotations

import pytest

from job_automation.candidate.domain.identity import WithheldIdentity, place_project_links, restore_links
from job_automation.candidate.domain.identity import withhold_identity as _withhold
from job_automation.candidate.domain.intake import ExtractedLink, ExtractedProject, ExtractedResume
from job_automation.candidate.domain.privacy import (
    sanitize_redacted_values,
)
from job_automation.shared.egress import mask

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


def withhold_identity(text: str) -> WithheldIdentity:
    first = text.partition("\n")[0].partition("|")[0]
    return _withhold(text, tuple(first.split()))


def test_name_and_links_are_withheld_and_nothing_else() -> None:
    held = withhold_identity(_SOURCE)
    folded = held.text.casefold()
    for private in ("zephyrine", "quillfeather", "zq-synthetic", "zqcodes", "zq-example", "555-0147", "@"):
        assert private not in folded
    for kept in ("Node.js", "ASP.NET", "Example Corp", "Software Developer", "2021 - 2024", "University of Testland"):
        assert kept in held.text
    assert mask(held.text, held.identifiers)[1] == {}  # the egress guard has nothing left to do


def test_code_restores_project_links_and_adds_the_header_links() -> None:
    held = withhold_identity(_SOURCE)
    token = next(t for t, url in held.urls if url.endswith("/widget"))
    assert token in held.text
    model = ExtractedResume(projects=[ExtractedProject(name="Widget", links=[ExtractedLink(type="repo", url=token)])])
    bare = ExtractedResume(projects=[ExtractedProject(
        name="Widget", links=[ExtractedLink(type="repo", url=token.strip("[]"))],
    )])  # fmt: skip
    assert restore_links(bare, held).projects == restore_links(model, held).projects
    restored = restore_links(model, held)
    assert restored.projects and restored.projects[0].links
    assert restored.projects[0].links[0].url == "https://github.com/zqcodes/widget"
    assert [(link.type, link.url) for link in restored.links or []] == [
        ("LinkedIn", "https://linkedin.com/in/zq-synthetic-profile"),
        ("GitHub", "https://github.com/zqcodes"),
        ("Website", "https://zq-example.dev"),
    ]



@pytest.mark.parametrize(("written", "behind", "kept"), [
    ("linkedin.com/in/zaraquill", "https://ca.linkedin.com/in/zaraquill", ["https://linkedin.com/in/zaraquill"]),
    ("linkedin.com/in/zaraquill", "https://www.linkedin.com/in/ZaraQuill/?trk=x", ["https://linkedin.com/in/zaraquill"]),
    ("github.com/zaraquill", "https://github.com/zaraquill#top", ["https://github.com/zaraquill"]),
    ("github.com/zaraquill", "https://github.com/zaraquill/widget", ["https://github.com/zaraquill"]),
    ("linkedin.com/in/zara-\nquill", "https://www.linkedin.com/in/zara-quill", ["https://www.linkedin.com/in/zara-quill"]),
    ("github.com/zaraquill", "https://gitlab.com/zaraquill", ["https://github.com/zaraquill", "https://gitlab.com/zaraquill"]),
    ("zaraquill.dev/a", "https://zaraquill.dev/b", ["https://zaraquill.dev/a", "https://zaraquill.dev/b"]),
])  # fmt: skip
def test_an_account_is_listed_once_however_its_link_is_written(written: str, behind: str, kept: list[str]) -> None:
    held = withhold_identity(f"Zara Quill\nzara@example.com | {written}\n\nExperience\nDeveloper\n\nLinks:\n{behind}")
    assert [link.url for link in restore_links(ExtractedResume(), held).links] == kept


def test_each_project_gets_the_link_written_for_it() -> None:
    source = """Zara Quill
zara@example.com | github.com/zaraquill | linkedin.com/in/zaraquill

Projects
Widget Lab: a small tool
2024 | github.com/zaraquill/wl-app
- Built it
Ledger
- Counts things
Shop
- Sells things

Links:
https://github.com/zaraquill/ledger
https://github.com/zaraquill/other
"""
    made_up = [ExtractedLink(type="repo", url="https://github.com/")]
    read = ExtractedResume(projects=[ExtractedProject(name=n, links=made_up) for n in ("Widget Lab", "Ledger", "Shop")])
    held = withhold_identity(source)
    placed = place_project_links(restore_links(read, held), held, source)
    assert [[link.url for link in project.links] for project in placed.projects] == [
        ["https://github.com/zaraquill/wl-app"], ["https://github.com/zaraquill/ledger"], [],
    ]  # fmt: skip


_HEADER = """Mireille Okonkwo-Vasquez
48 Larkspur Quay, Unit 1207
Toronto, ON M6H 9Z9

Summary
Developer in Toronto building agent services.

Experience
Software Developer, Example Corp (2021 - 2024)
"""


def test_the_contact_header_is_not_sent_and_is_masked_later() -> None:
    held = withhold_identity(_HEADER)
    assert held.text.startswith("Summary\n")
    for private in ("Larkspur", "M6H", "1207", "Mireille"):
        assert private not in held.text
    assert "48 Larkspur Quay" in held.identifiers.streets and held.identifiers.postal_codes == ("M6H 9Z9",)


def test_a_placeholder_returned_by_the_model_is_dropped_from_the_profile() -> None:
    assert sanitize_redacted_values({"first_name": "[NAME]", "professional_summary": "I am [HANDLE]."}) == {
        "professional_summary": "I am ."
    }
