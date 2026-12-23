"""A PDF's link annotations are added only when the page does not already show the address."""

from __future__ import annotations

import pytest

from job_automation.infrastructure.documents.decoder import _is_written_out

_LINE = "Toronto · github.com/example-owner · linkedin.com/in/example-owner"


@pytest.mark.parametrize(("uri", "shown"), [
    ("https://github.com/example-owner", True),
    ("https://www.linkedin.com/in/example-owner/", True),
    ("https://github.com/example-owner/project", False),
    ("https://github.com/example", False),
    ("https://example.test/portfolio", False),
])  # fmt: skip
def test_an_address_the_page_shows_is_not_listed_twice(uri: str, shown: bool) -> None:
    assert _is_written_out(uri, _LINE) is shown


def test_a_page_of_the_profile_does_not_stand_for_the_profile() -> None:
    assert not _is_written_out("https://github.com/example-owner", "Code: github.com/example-owner/project")
