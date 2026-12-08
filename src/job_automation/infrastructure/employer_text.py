"""Employer posting text over HTTP; any failure means no text."""

from __future__ import annotations

import httpx

from job_automation.infrastructure.jobspy_adapter import sanitize_description


class HttpEmployerText:
    def __init__(
        self, *, max_bytes: int, timeout_s: float = 20.0, client: httpx.AsyncClient | None = None
    ) -> None:
        self.max_bytes = max_bytes
        self.client = client or httpx.AsyncClient(timeout=timeout_s, follow_redirects=True)

    async def fetch_text(self, url: str) -> str | None:
        if not url.startswith(("https://", "http://")):
            return None
        try:
            response = await self.client.get(url)
        except httpx.HTTPError:
            return None
        host = response.url.host
        if response.status_code != 200 or host == "linkedin.com" or host.endswith(".linkedin.com"):
            return None
        return sanitize_description(response.text, max_bytes=self.max_bytes)[0]
