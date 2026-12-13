"""Employer posting text over HTTP; any failure means no text."""

from __future__ import annotations

import httpx

from job_automation.infrastructure.search.jobspy_adapter import sanitize_description


class HttpEmployerText:
    def __init__(
        self, *, max_bytes: int, timeout_s: float = 20.0, client: httpx.AsyncClient | None = None
    ) -> None:
        self.max_bytes, self.timeout_s, self.client = max_bytes, timeout_s, client  # a given client stays the caller's

    async def fetch_text(self, url: str) -> str | None:
        if not url.startswith(("https://", "http://")):
            return None
        client = self.client or httpx.AsyncClient(timeout=self.timeout_s, follow_redirects=True)
        try:
            response = await client.get(url)
        except httpx.HTTPError:
            return None
        finally:
            if client is not self.client:  # an owned client lives for one fetch: nothing is left open at teardown
                await client.aclose()
        host = response.url.host
        if response.status_code != 200 or host == "linkedin.com" or host.endswith(".linkedin.com"):
            return None
        return sanitize_description(response.text, max_bytes=self.max_bytes)[0]
