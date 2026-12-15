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
    "url",
    [
        "https://greenhouse.io.evil.test/x",
        "https://evil.test/?u=boards.greenhouse.io",
        "",
        None,
        "http://[::1",
        "not a url at all",
    ],
)
def test_form_site_rejects_spoofed_hosts(url: str | None) -> None:
    site = form_site(url)
    kind: str = site.kind
    assert kind in ("external", "unknown")
    assert kind != "greenhouse"


def test_form_site_empty_is_unknown() -> None:
    assert form_site("").kind == "unknown"
    assert form_site(None).kind == "unknown"


# Happy cases
def test_form_site_boards_greenhouse_is_greenhouse() -> None:
    assert form_site("https://boards.greenhouse.io/acme/jobs/123").kind == "greenhouse"


def test_form_site_jobs_lever_is_lever() -> None:
    assert form_site("https://jobs.lever.co/acme/abc").kind == "lever"


def test_form_site_ca_indeed_is_indeed() -> None:
    assert form_site("https://ca.indeed.com/viewjob?jk=1").kind == "indeed"


def test_form_site_employer_host_is_external_with_label() -> None:
    site = form_site("https://careers.acme-corp.example/jobs/7")
    assert site.kind == "external"
    assert site.host == "careers.acme-corp.example"
    assert site.label() == "external:careers.acme-corp.example"


def test_form_site_gh_jid_employer_url_is_external() -> None:
    # D12: embedded Greenhouse iframe boards on employer pages are not greenhouse.
    site = form_site("https://careers.acme-corp.example/jobs?gh_jid=4567")
    assert site.kind == "external"
    assert site.label() == "external:careers.acme-corp.example"


def test_form_site_label_for_known_kind_is_kind() -> None:
    assert form_site("https://boards.greenhouse.io/acme/jobs/1").label() == "greenhouse"


# parse_form_sites
def test_parse_form_sites_none_and_empty_mean_no_filter() -> None:
    assert parse_form_sites(None) is None
    assert parse_form_sites("") is None


def test_parse_form_sites_comma_list_returns_set() -> None:
    assert parse_form_sites("greenhouse,lever") == frozenset({"greenhouse", "lever"})


def test_parse_form_sites_unknown_kind_raises_config_error() -> None:
    with pytest.raises(FormSiteConfigError) as exc:
        parse_form_sites("greenhous")
    assert exc.value.code == "config:form_site_invalid"
