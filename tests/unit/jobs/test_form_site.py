"""Form site domain (stage-35 S1, D1/D3/D12, Threat 1)."""

from __future__ import annotations

import pytest

from job_automation.jobs.domain.sites import FormSiteConfigError, form_site, parse_form_sites


# Spoofed, empty and malformed URLs never match an ATS kind and never raise.
@pytest.mark.parametrize(
    ("url", "label"),
    [
        ("https://greenhouse.io.evil.test/x", "external:greenhouse.io.evil.test"),
        ("https://evil.test/?u=boards.greenhouse.io", "external:evil.test"),
        ("http://[::1", "unknown"),
        ("not a url at all", "unknown"),
        (None, "unknown"),
        ("https://boards.greenhouse.io/acme/jobs/123", "greenhouse"),
        ("https://grnh.se/abc", "greenhouse"),
        ("https://jobs.lever.co/acme/abc", "lever"),
        ("https://acme.icims.com/jobs/1", "ats"),
        # D12: embedded Greenhouse iframe boards on employer pages are not greenhouse.
        ("https://careers.example/jobs?gh_jid=4567", "external:careers.example"),
    ],
)
def test_form_site_label(url: str | None, label: str) -> None:
    assert form_site(url).label() == label


def test_parse_form_sites() -> None:
    assert parse_form_sites(None) is None and parse_form_sites("") is None
    assert parse_form_sites("greenhouse,lever") == frozenset({"greenhouse", "lever"})
    for raw in ("greenhous", "ats"):  # "ats" is a host kind, never a --form-site choice
        with pytest.raises(FormSiteConfigError):
            parse_form_sites(raw)
