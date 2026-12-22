"""The local page: `python -m job_automation web`. A standard-library server for one person on one computer.

It holds personal data, so it listens on 127.0.0.1 only and every request needs the cookie of this launch and the
right Host; a POST also needs our own Origin. A link sets the cookie once: the link given to the browser can be read
in the list of running programs, so it is not the secret and stops working when used. Nothing about a request is
logged.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import threading
import webbrowser
from collections.abc import Callable
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from job_automation.entrypoints import _set_aside, _web_owner
from job_automation.entrypoints._prompts import AutoRun
from job_automation.entrypoints._web_run import NotAllowed, RunController, default_auto_run, plain_error
from job_automation.entrypoints.config import AppSettings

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


def _set_aside_jobs() -> dict[str, Any]:
    return {"jobs": [asdict(entry) for entry in _set_aside.set_aside(AppSettings())]}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0, auto_run: Callable[[], AutoRun] = default_auto_run) -> None:
        super().__init__((_HOST, port), _Handler)
        self.token = secrets.token_urlsafe(32)  # the cookie secret: never in a link
        opened, printed = secrets.token_urlsafe(32), secrets.token_urlsafe(32)  # each works once
        self.links, self._opened, self._printed = {opened, printed}, opened, printed
        self.authority = f"{_HOST}:{self.server_address[1]}"
        self.cookie = f"workcopilot_{self.server_address[1]}"
        self.run = RunController(auto_run)
        self.key = _web_owner.KeyHolder()
        self.uploading = threading.Lock()
        self.candidate = _web_owner.status()

    @property
    def url(self) -> str:
        """The link handed to the browser."""
        return f"http://{self.authority}/?token={self._opened}"

    @property
    def spare_url(self) -> str:
        """The link shown in the window, for when the browser did not open. It is on no command line."""
        return f"http://{self.authority}/?token={self._printed}"

    def use_link(self, given: str) -> bool:
        try:
            self.links.remove(given)  # atomic, so two requests cannot both use it
        except KeyError:
            return False
        return True

    def handle_error(self, request: Any, client_address: Any) -> None:
        print(f"web: request_failed {type(sys.exception()).__name__}", file=sys.stderr)

    def state(self) -> dict[str, Any]:
        return {
            "key": self.key.where,
            "chrome": _web_owner.chrome_found(),
            **self.candidate,
            "run": self.run.state(),
            "decision": self.run.prompts.decision() if self.run.active else None,
        }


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

    def _token_matches(self, given: str) -> bool:
        return hmac.compare_digest(given.encode(), self.server.token.encode())

    def _has_cookie(self) -> bool:
        cookies = dict(
            part.strip().split("=", 1) for part in self.headers.get("Cookie", "").split(";") if "=" in part
        )
        return self._token_matches(cookies.get(self.server.cookie, ""))

    def _allowed(self, *, post: bool) -> bool:
        if self.headers.get("Host") != self.server.authority:  # DNS rebinding
            self._refuse(421, "Wrong host.")
            return False
        origin = self.headers.get("Origin")
        if (post or origin is not None) and origin != f"http://{self.server.authority}":
            self._refuse(403, "Wrong origin.")
            return False
        if not self._has_cookie():
            self._refuse(401, "Open the page from the link shown in the WorkCopilot window.")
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
                return self._refuse(401, "This link was already used or is old. Use the one in the WorkCopilot "
                                    "window, or start WorkCopilot again.")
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
            if url.path == "/api/profile":
                return self._json(_web_owner.profile())
            if url.path == "/api/set-aside":
                return self._json(_set_aside_jobs())
            if url.path == "/api/answers":
                return self._json(_web_owner.saved_answers())
            parts = url.path.split("/")
            if len(parts) == 4 and parts[1] == "files" and (data := self.server.run.prompts.file(parts[2], parts[3])):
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
                return self._upload(body)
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

    def _upload(self, body: bytes) -> None:
        server = self.server
        if server.key.where is None:
            raise NotAllowed("Add your NVIDIA key first.")
        if server.run.active:
            raise NotAllowed("Stop the search before you change your résumé.")
        if not server.uploading.acquire(blocking=False):
            raise NotAllowed("It’s still reading your résumé.")
        try:
            def lines(header: str) -> list[str] | None:  # absent until the owner has checked the lines
                value = self.headers.get(header)
                return None if value is None else [str(line) for line in json.loads(unquote(value))]

            name = unquote(self.headers.get("X-Owner-Name", ""))
            review = _web_owner.upload(body, name, lines("X-Private-Lines"), lines("X-Released-Lines"))
        finally:
            server.candidate = _web_owner.status()
            server.uploading.release()
        self._json(server.state() | ({"review": review} if review else {}))

    def _act(self, path: str, data: dict[str, Any]) -> None:
        server = self.server
        if path == "/api/key":
            server.key.save(str(data["key"]).strip())
        elif path == "/api/profile":
            if server.run.active:
                raise NotAllowed("Stop the search before you change your details.")
            try:
                saved = _web_owner.save_profile(data)
            finally:
                server.candidate = _web_owner.status()
            return self._json(saved)
        elif path == "/api/start":
            if server.key.where is None or not server.candidate["ready"]:
                raise NotAllowed("It needs your key and your résumé first.")
            if server.run.active:
                raise NotAllowed("It’s already looking.")
            server.run.start(*_web_owner.search_terms(str(data["title"]), str(data["location"])))
        elif path == "/api/set-aside":
            if server.run.active:
                raise NotAllowed("Stop the search first.")
            _set_aside.act(AppSettings(), str(data["id"]), str(data["action"]))
            return self._json(_set_aside_jobs())
        elif path == "/api/answers":
            _web_owner.change_answer(data)
            return self._json(_web_owner.saved_answers())
        elif path == "/api/stop":
            server.run.stop()
        elif path == "/api/answer":
            server.run.prompts.answer(str(data["id"]), data["value"])
        else:
            return self._refuse(404, "Not found.")
        self._json(server.state())


def serve(port: int = 0, *, open_browser: bool = True) -> int:
    os.environ["JOB_AGENT_LLM_PROVIDER"] = "nvidia"  # v1 has one provider, and the page says so
    server = Server(port)
    link = server.spare_url if open_browser else server.url
    print(f"WorkCopilot is ready. If your browser didn’t open, use this link. It works once:\n\n  {link}\n")
    print("Leave this window open while you use it. Close it when you’re done.", flush=True)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, (server.url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        server.run.stop()
        server.run.join(15)
        server.server_close()
    return 0
