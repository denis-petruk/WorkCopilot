"""The local page: `python -m job_automation`. A standard-library server for one person on one computer.

It holds personal data, so it listens on 127.0.0.1 only and every request needs the cookie of this launch and the
right Host; a POST also needs our own Origin. A link sets the cookie once: the link given to the browser can be read
in the list of running programs, so it is not the secret and stops working when used. Nothing about a request is
logged.
"""

from __future__ import annotations

import hmac
import json
import secrets
import sys
import threading
import webbrowser
from collections.abc import Callable
from dataclasses import asdict
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, Final
from urllib.parse import parse_qs, urlsplit

from job_automation.entrypoints._owner import (
    NotAllowed,
    Owner,
    chrome_found,
    personal_info,
    plain_error,
    search_terms,
)
from job_automation.entrypoints._search import Ending, search_jobs
from job_automation.entrypoints._web_run import RunController, WebPerson
from job_automation.entrypoints.config import AppSettings
from job_automation.orchestration.run_ports import RunEvent

_HOST = "127.0.0.1"
_MAX_JSON = 65_536
_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/im-fell.woff2": ("im-fell.woff2", "font/woff2"),
    "/im-fell-italic.woff2": ("im-fell-italic.woff2", "font/woff2"),
}
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
    "font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_PDF_CSP = "default-src 'self'; object-src 'self'; frame-ancestors 'none'"
_LOCKED: Final = (
    "WorkCopilot opens only in the browser that used its private link, and each link works once. If the page is open "
    "in another tab or browser, go on there. If not, close the WorkCopilot window and start it again: it opens your "
    "browser by itself."
)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0) -> None:
        super().__init__((_HOST, port), _Handler)
        self.token = secrets.token_urlsafe(32)  # the cookie secret: never in a link
        self._link: str | None = secrets.token_urlsafe(32)  # works once
        self.authority = f"{_HOST}:{self.server_address[1]}"
        self.cookie = f"workcopilot_{self.server_address[1]}"
        self.run = RunController()
        self.owner = Owner()
        self.changing = threading.Lock()  # one change to the key, résumé or details at a time

    @property
    def url(self) -> str:
        """The link handed to the browser."""
        return f"http://{self.authority}/?token={self._link}"

    def use_link(self, given: str) -> bool:
        with self.changing:
            fits = self._link is not None and hmac.compare_digest(given.encode(), self._link.encode())
            self._link = None if fits else self._link
        return fits

    def handle_error(self, request: Any, client_address: Any) -> None:
        print(f"web: request_failed {type(sys.exception()).__name__}", file=sys.stderr)

    def state(self) -> dict[str, Any]:
        return {
            "step": self.owner.step,
            "suggested_name": self.owner.draft.suggested if self.owner.draft else "",
            "key": self.owner.key.where,
            "chrome": chrome_found(),
            "outdated": self.owner.outdated,
            "switches": asdict(self.run.switches),
            "run": self.run.state(),
            "decision": self.run.person.decision() if self.run.active else None,
        }

    def begin(self, data: dict[str, Any]) -> None:
        """The one button: everything typed is checked first, then it reads, saves and searches without asking."""
        owner = self.owner
        if owner.step not in ("check", "ready"):
            raise NotAllowed("It needs your key and your résumé first.")
        details = personal_info(data["contacts"]) if owner.step == "check" else None
        if details is not None:
            owner.recheck(str(data["contacts"]["name"]))
        ticked = owner.ticked(data)
        title, location = search_terms(str(data["title"]), str(data["location"]), owner.candidate)

        async def work(person: WebPerson, say: Callable[[RunEvent], None]) -> Ending:
            if details is not None:
                say(RunEvent("note", "Reading your résumé."))
                await owner.save(details, ticked)
            return await search_jobs(AppSettings(), person, say, title=title, location=location)

        self.run.start(work)


class _Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 60

    def log_message(self, format: str, *args: Any) -> None:
        """No request logging: addresses and errors could carry the token or personal data."""

    def version_string(self) -> str:
        return "WorkCopilot"

    def _send(
        self, code: int, body: bytes, kind: str, *, csp: str = _CSP, headers: tuple[tuple[str, str], ...] = ()
    ) -> None:
        self.send_response(code)
        for name, value in (
            ("Content-Type", kind),
            ("Content-Length", str(len(body))),
            ("Content-Security-Policy", csp),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "same-origin"),
            ("Cross-Origin-Resource-Policy", "same-origin"),
            *headers,
        ):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value: Any, code: int = 200) -> None:
        self._send(code, json.dumps(value).encode(), "application/json")

    def _refuse(self, code: int, reason: str) -> None:
        self.close_connection = True  # the body, if any, is not read
        self._json({"error": reason}, code)

    def _locked(self) -> None:
        """This browser did not open the page with the link of this start: say in words what to do."""
        if urlsplit(self.path).path != "/":
            return self._refuse(401, _LOCKED)
        self.close_connection = True
        page = f"<!doctype html><html lang=en><title>WorkCopilot</title><h1>This page is locked</h1><p>{_LOCKED}</p>"
        self._send(401, page.encode(), "text/html; charset=utf-8")

    def _has_cookie(self) -> bool:
        given = SimpleCookie(self.headers.get("Cookie", "")).get(self.server.cookie)
        return given is not None and hmac.compare_digest(given.value.encode(), self.server.token.encode())

    def _allowed(self, *, post: bool) -> bool:
        if self.headers.get("Host") != self.server.authority:  # DNS rebinding
            self._refuse(421, "Wrong host.")
            return False
        origin = self.headers.get("Origin")
        if (post or origin is not None) and origin != f"http://{self.server.authority}":
            self._refuse(403, "Wrong origin.")
            return False
        if not self._has_cookie():
            self._locked()
            return False
        return True

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        given = parse_qs(url.query).get("token", [""])[0]
        if url.path == "/" and given and self.headers.get("Host") == self.server.authority:
            headers: tuple[tuple[str, str], ...] = (("Location", "/"),)
            if self.server.use_link(given):
                cookie = f"{self.server.cookie}={self.server.token}; HttpOnly; SameSite=Strict; Path=/"
                headers = (("Set-Cookie", cookie), *headers)
            elif not self._has_cookie():
                return self._locked()
            return self._send(303, b"", "text/plain", headers=headers)
        if not self._allowed(post=False):
            return
        try:
            if url.path in _ASSETS:
                name, kind = _ASSETS[url.path]
                asset = resources.files("job_automation.entrypoints") / "web_assets" / name
                return self._send(200, asset.read_bytes(), kind)
            if url.path == "/api/state":
                return self._json(self.server.state())
            if url.path == "/api/details":
                return self._json(self.server.owner.details())
            parts = url.path.split("/")
            if len(parts) == 4 and parts[1] == "files" and (data := self.server.run.person.file(parts[2], parts[3])):
                return self._send(200, data, "application/pdf", csp=_PDF_CSP)
            self._refuse(404, "Not found.")
        except NotAllowed as exc:
            self._json({"error": str(exc)}, 409)

    def do_POST(self) -> None:
        if not self._allowed(post=True):
            return
        path = urlsplit(self.path).path
        length = self.headers.get("Content-Length", "")
        if not length.isdigit():
            return self._refuse(411, "The size of the request is missing.")
        limit = AppSettings().max_resume_bytes if path == "/api/resume" else _MAX_JSON
        if int(length) > limit:
            return self._refuse(413, f"That file is too large. The limit is {limit // 1_048_576} MB.")
        body = self.rfile.read(int(length))
        try:
            if path == "/api/resume":
                return self._change(lambda owner: owner.upload(body))
            if self.headers.get("Content-Type") != "application/json":
                return self._refuse(415, "Expected JSON.")
            data = json.loads(body or b"{}")
            if not isinstance(data, dict):
                raise ValueError("object")
            self._act(path, data)
        except NotAllowed as exc:
            self._json({"error": str(exc)}, 409)
        except (KeyError, TypeError, AttributeError, ValueError):
            self._refuse(400, "The request was not understood.")
        except Exception as exc:  # answer the page instead of dropping the connection
            print(f"web: request_failed {type(exc).__name__}", file=sys.stderr)
            self._refuse(500, plain_error(exc))

    def _change(self, change: Callable[[Owner], None]) -> None:
        """One change to what the owner gave; the search reads it, so not while that runs."""
        server = self.server
        if server.run.active:
            raise NotAllowed("Stop the search first.")
        if not server.changing.acquire(blocking=False):
            raise NotAllowed("It’s still busy with the last thing. Give it a moment.")
        try:
            change(server.owner)
        finally:
            server.changing.release()
        self._json(server.state())

    def _act(self, path: str, data: dict[str, Any]) -> None:
        server = self.server
        changes: dict[str, Callable[[Owner], None]] = {
            "/api/key": lambda owner: owner.key.save(str(data["key"]).strip()),
            "/api/name": lambda owner: owner.name(str(data["name"])),
            "/api/details": lambda owner: owner.change(data),
            "/api/begin": lambda _owner: server.begin(data),
        }
        if path in changes:
            return self._change(changes[path])
        if path == "/api/stop":
            server.run.stop()
        elif path == "/api/switches":  # also during a search: it counts from the next stop
            review, auto_submit = data["review"], data["auto_submit"]
            if not isinstance(review, bool) or not isinstance(auto_submit, bool):
                raise ValueError("switch")
            server.run.switches.review, server.run.switches.auto_submit = review, auto_submit
        elif path == "/api/answer":
            server.run.person.answer(str(data["id"]), str(data["answer"]))
        else:
            return self._refuse(404, "Not found.")
        self._json(server.state())


def serve(port: int = 0, *, open_browser: bool = True) -> int:
    server = Server(port)
    link = server.url
    print(f"WorkCopilot is ready. If your browser didn’t open, use this link. It works once:\n\n  {link}\n")
    print("Leave this window open while you use it. Close it when you’re done.", flush=True)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, (link,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        server.run.stop()
        server.run.join(15)
        server.server_close()
    return 0
