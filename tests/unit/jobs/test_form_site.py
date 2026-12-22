"""Form site domain (stage-35 S1, D1/D3/D12, Threat 1)."""

from __future__ import annotations

import pytest

from job_automation.jobs.domain.sites import (
    FormSiteConfigError,
    form_site,
    parse_form_sites,
)


# S35-01 failure: spoofed, empty and malformed URLs never match an ATS kind and never raise.
@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://greenhouse.io.evil.test/x", "external"),
        ("https://evil.test/?u=boards.greenhouse.io", "external"),
        ("", "unknown"),
        (None, "unknown"),
        ("http://[::1", "unknown"),
        ("not a url at all", "unknown"),
    ],
)
def test_form_site_rejects_spoofed_hosts(url: str | None, kind: str) -> None:
    assert form_site(url).kind == kind


@pytest.mark.parametrize(
    ("url", "label"),
    [
        ("https://boards.greenhouse.io/acme/jobs/123", "greenhouse"),
        ("https://grnh.se/abc", "greenhouse"),  # S39-01
        ("https://jobs.lever.co/acme/abc", "lever"),
        ("https://ca.indeed.com/viewjob?jk=1", "indeed"),
        ("https://careers.acme-corp.example/jobs/7", "external:careers.acme-corp.example"),
        # D12: embedded Greenhouse iframe boards on employer pages are not greenhouse.
        ("https://careers.acme-corp.example/jobs?gh_jid=4567", "external:careers.acme-corp.example"),
    ],
)
def test_form_site_label(url: str, label: str) -> None:
    assert form_site(url).label() == label


def test_parse_form_sites() -> None:
    assert parse_form_sites(None) is None
    assert parse_form_sites("") is None
    assert parse_form_sites("greenhouse,lever") == frozenset({"greenhouse", "lever"})


# S39-01 (failure): "ats" is a host kind, never a --form-site filter choice
@pytest.mark.parametrize("raw", ["greenhous", "ats"])
def test_parse_form_sites_unknown_kind_raises_config_error(raw: str) -> None:
    with pytest.raises(FormSiteConfigError) as exc:
        parse_form_sites(raw)
    assert exc.value.code == "config:form_site_invalid"


# S39-01 (happy): ATS hosts classify offline; no socket call is made
_ATS_HOSTS = {
    "https://acme.icims.com/jobs/1": "ats",
    "https://acme.bamboohr.com/careers/2": "ats",
    "https://acme.dayforcehcm.com/jobs/3": "ats",
    "https://apply.workable.com/acme/j/4": "ats",
    "https://acme.sapsf.eu/career/5": "ats",
    "https://acme.oraclecloud.com/hcmUI/CandidateExperience/6": "ats",
    "https://acme.applytojobs.ca/7": "ats",
    "https://acme.recruiterbox.com/8": "ats",
    "https://boards.greenhouse.io/acme/jobs/9": "greenhouse",
    "https://job-boards.greenhouse.io/acme/jobs/10": "greenhouse",
}


def test_form_site_ats_hosts_classify_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    def _no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("network touched during form_site classification")

    monkeypatch.setattr(socket, "socket", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)
    for url, kind in _ATS_HOSTS.items():
        assert form_site(url).kind == kind, url
