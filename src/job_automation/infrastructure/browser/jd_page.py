"""Headless, profile-free page read for a job description. Challenges are reported, never solved."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from job_automation.forms.page import PageSnapshot, detect_challenge
from job_automation.infrastructure.jobspy_adapter import sanitize_description
from job_automation.infrastructure.llm.job_inference import is_jd_heading
from job_automation.jobs.pipeline import PageRead, SkipReason

_LOGIN = re.compile(r"(?:^|[/_.-])(?:log-?in|sign[-_]?in|sso|o?auth)(?=$|[/_.-])", re.IGNORECASE)

_READ = """() => ({
  markers: [...document.querySelectorAll('[id],[class]')].flatMap(e => [e.id, ...e.classList]).filter(t => t),
  frames: [...document.querySelectorAll('iframe')].map(f => f.src),
  password: !!document.querySelector('input[type=password]'),
  blocks: [...['article', 'main', 'section'].flatMap(t => [...document.querySelectorAll(t)]), document.body]
    .filter(e => e).slice(0, 50).map(e => e.innerText),
})"""


def _default_launcher() -> Any:
    from playwright.async_api import async_playwright

    return async_playwright()


class PlaywrightJDPage:
    def __init__(self, launcher: Any = _default_launcher) -> None:
        self._launcher = launcher

    async def read(self, url: str) -> PageRead:
        """A fresh headless browser per call; any driver, launch or navigation error reads as status 0."""
        try:
            async with self._launcher() as runtime:
                browser = await runtime.chromium.launch(headless=True)
                try:
                    page = await (await browser.new_context()).new_page()
                    response = await page.goto(url)
                    raw = await page.evaluate(_READ)
                finally:
                    await browser.close()
        except Exception:
            return PageRead(status=0, final_url=url)
        snapshot = PageSnapshot(frames=tuple(raw["frames"]), markers=tuple(raw["markers"]))
        return PageRead(
            status=response.status if response is not None else 0,
            final_url=page.url,
            challenge=detect_challenge(snapshot),
            password_field=bool(raw["password"]),
            blocks=tuple(str(block) for block in raw["blocks"]),
        )

def locate_jd(read: PageRead, *, max_bytes: int = 131_072) -> str | SkipReason:
    """The first tagged block with at least two section headings, sanitized like a JobSpy description.

    Walls, LinkedIn redirects, dead links and text with identifiers or over ``max_bytes`` are skip reasons.
    """
    if not read.status or read.status >= 400:
        return "jd_unreachable"
    final = urlsplit(read.final_url)
    host = (final.hostname or "").lower()
    linkedin = host == "linkedin.com" or host.endswith(".linkedin.com")
    if linkedin or read.challenge or read.password_field or _LOGIN.search(final.path):
        return "jd_blocked"
    for block in read.blocks:
        if sum(1 for line in block.splitlines() if is_jd_heading(line)) >= 2:
            text, issue = sanitize_description(block, max_bytes=max_bytes)
            return text if text is not None else ("jd_not_found" if issue == "missing" else "jd_blocked")
    return "jd_not_found"
