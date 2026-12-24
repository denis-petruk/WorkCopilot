"""The name code finds. The owner sees it before anything is sent; asking is better than taking a job title."""

from __future__ import annotations

import pytest

from job_automation.candidate.domain.identity import likely_name


@pytest.mark.parametrize(("text", "name"), [
    ("Mina Example\nToronto, ON", "Mina Example"),
    ("MINA EXAMPLE | Backend Developer\nmina@example.test", "Mina Example"),
    ("# cv\n\n# CV \u2013 Mina Example\n\n**Location:** Toronto, ON", "Mina Example"),
    ("**Name:** Mina van der Example", "Mina van der Example"),
    ("Python Developer\nMina Example", "Mina Example"),
    ("Growth Marketing\nMina Example\nlinkedin.com/in/mina-example-1", "Mina Example"),  # the address agrees
    ("Full Stack Developer\n## Experience\nMina Example", ""),
    ("Built an API in Python and SQL\n555-0100", ""),
    ("", ""),
])  # fmt: skip
def test_the_name_is_found_in_the_first_lines_or_left_empty(text: str, name: str) -> None:
    assert likely_name(text) == name
