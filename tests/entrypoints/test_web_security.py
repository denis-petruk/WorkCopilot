"""The local page refuses anything that is not this browser on this computer, and leaks nothing."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from job_automation.entrypoints import _web_owner, web
from tests.support.web_rig import KEY, PDF_HEADERS, MemoryKeys, Page, ScriptedRun, serving

_ROUTES = [("GET", "/"), ("GET", "/app.js"), ("GET", "/api/state"), ("GET", "/api/profile"), ("POST", "/api/stop"),
           ("GET", "/api/answers"), ("POST", "/api/answers")]


@pytest.fixture
def page(monkeypatch: pytest.MonkeyPatch) -> Iterator[Page]:
    with serving(monkeypatch, ScriptedRun()) as running:
        yield running


def test_listens_on_loopback_only(page: Page) -> None:
    assert page.server.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize(("method", "path"), _ROUTES)
@pytest.mark.parametrize("token", ["", "wrong"])
def test_every_request_needs_the_launch_token(page: Page, method: str, path: str, token: str) -> None:
    assert page.request(method, path, {} if method == "POST" else None, token=token)[0] == 401


def test_a_link_works_once_and_never_carries_the_cookie_secret(page: Page) -> None:
    link = "/?" + page.server.url.split("?")[1]
    assert page.server.token not in page.server.url + page.server.spare_url

    status, headers, _ = page.request("GET", link, token="")
    assert status == 303 and headers["Location"] == "/"
    assert "HttpOnly" in headers["Set-Cookie"] and "SameSite=Strict" in headers["Set-Cookie"]

    status, headers, _ = page.request("GET", link, token="")  # a second user who saw the command line
    assert status == 401 and "Set-Cookie" not in headers
    assert page.request("GET", link)[0] == 303  # the owner's own tab, which has the cookie, goes to the page
    assert page.request("GET", "/?token=old", token="")[0] == 401
    assert page.request("GET", f"/?token={page.server.token}", token="")[0] == 401
    assert page.request("GET", "/?" + page.server.spare_url.split("?")[1], token="")[0] == 303  # the printed one


def test_each_launch_has_its_own_token(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as other:
        assert other.server.token != page.server.token and len(page.server.token) >= 32


@pytest.mark.parametrize("host", ["evil.example", "localhost:1", "127.0.0.1"])
def test_a_rebound_host_name_is_refused(page: Page, host: str) -> None:
    assert page.request("GET", "/api/state", host=host)[0] == 421
    assert page.request("GET", "/?" + page.server.url.split("?")[1], host=host)[0] == 421


@pytest.mark.parametrize("origin", ["http://evil.example", "null", ""])
def test_a_post_from_another_site_is_refused(page: Page, origin: str) -> None:
    assert page.request("POST", "/api/key", {"key": KEY}, origin=origin)[0] == 403
    assert not MemoryKeys.saved


def test_oversized_bodies_are_refused_before_they_are_read(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOB_AGENT_MAX_RESUME_BYTES", "1000")
    assert page.request("POST", "/api/resume", headers={"Content-Length": "1001"})[0] == 413
    assert page.request("POST", "/api/key", headers={"Content-Length": "70000"})[0] == 413
    assert page.request("POST", "/api/key", headers={"Content-Length": "-1"})[0] == 411


def test_responses_forbid_external_resources_and_caching(page: Page) -> None:
    _, headers, _ = page.request("GET", "/")
    csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp and "unsafe" not in csp
    assert headers["Cache-Control"] == "no-store" and headers["X-Content-Type-Options"] == "nosniff"


def test_assets_load_nothing_external_and_never_build_markup() -> None:
    assets = Path(web.__file__).parent / "web_assets"
    script = (assets / "app.js").read_text(encoding="utf-8")
    unsafe = ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "document.write")
    assert not any(word in script for word in unsafe)
    markup = (assets / "index.html").read_text(encoding="utf-8")
    assert "http://" not in markup and "https://" not in markup and "<style" not in markup
    assert "@import" not in (assets / "app.css").read_text(encoding="utf-8")


def test_the_key_goes_to_the_keychain_and_is_never_shown_or_logged(
    page: Page, capfd: pytest.CaptureFixture[str]
) -> None:
    status, _, body = page.request("POST", "/api/key", {"key": KEY})
    assert status == 200 and MemoryKeys.saved == {_web_owner.KEY_REF: KEY}
    assert page.state()["key"] == "keychain"
    assert KEY.encode() not in body + page.request("GET", "/api/state")[2]
    root = Path(os.environ["JOB_AGENT_APP_DATA_ROOT"])
    assert not any(KEY.encode() in path.read_bytes() for path in root.rglob("*") if path.is_file())
    page.request("GET", "/api/state", token="wrong")
    out, err = capfd.readouterr()
    assert out + err == ""


def test_without_a_keychain_the_key_stays_in_this_session(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(*_: object) -> None:
        raise RuntimeError("no keyring")

    monkeypatch.setattr(MemoryKeys, "set", unavailable)
    assert page.request("POST", "/api/key", {"key": KEY})[0] == 200
    assert page.state()["key"] == "session"


@pytest.mark.parametrize("key", ["", "short", "has spaces in it so it is not a key"])
def test_a_bad_key_is_refused_without_echoing_it(page: Page, key: str) -> None:
    status, _, body = page.request("POST", "/api/key", {"key": key})
    assert status == 409 and (not key or key.encode() not in body)


def test_a_file_that_is_not_a_pdf_is_refused(page: Page) -> None:
    page.request("POST", "/api/key", {"key": KEY})
    status, _, body = page.request("POST", "/api/resume", b"hello", headers=PDF_HEADERS)
    assert status == 409 and b"PDF" in body


def test_an_upload_without_the_owners_name_is_refused(page: Page) -> None:
    page.request("POST", "/api/key", {"key": KEY})
    status, _, body = page.request("POST", "/api/resume", b"%PDF-1.5", headers={"Content-Type": "application/pdf"})
    assert status == 409 and b"full name" in body


def test_the_search_cannot_start_before_setup_and_the_location_is_checked(page: Page) -> None:
    assert page.request("POST", "/api/start", {"title": "", "location": "CA"})[0] == 409
    with pytest.raises(Exception, match="two letters for the country"):
        _web_owner.search_terms("", "Canada")


def test_there_is_no_route_that_submits(page: Page) -> None:
    assert page.request("POST", "/api/submit", {})[0] == 404
    assert b">Submit<" not in page.request("GET", "/")[2]
