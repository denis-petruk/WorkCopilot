"""Synthetic in-memory ATS browser: blanks, repeaters, wizard pages, walls, no network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from domain.application import FormField

_PAGES: dict[str, list[FormField]] = {
    "standard_form": [
        FormField(selector="#first", label="First name", field_type="text", required=True),
        FormField(selector="#last", label="Last name", field_type="text", required=True),
        FormField(selector="#email", label="Email", field_type="text", required=True),
        FormField(selector="#resume", label="Resume", field_type="file", required=True),
    ],
    "repeater_grows": [
        FormField(
            selector="#work_experience_0_title",
            label="Job title",
            field_type="text",
            required=True,
            section="work_experience_0",
        ),
        FormField(
            selector="#work_experience_0_company",
            label="Company",
            field_type="text",
            required=True,
            section="work_experience_0",
        ),
    ],
    "multi_step": [
        FormField(selector="#first", label="First name", field_type="text", required=True),
    ],
    "validation_errors": [
        FormField(selector="#email", label="Email", field_type="text", required=True),
    ],
    "blocked_captcha": [],
    "auth_screen": [],
}


class FakeAtsBrowser:
    """Deterministic BrowserFormDriver double used by offline tests and the test lane."""

    def __init__(self, page: str = "standard_form") -> None:
        if page not in _PAGES:
            raise ValueError(f"Unknown synthetic ATS page: {page}")
        self.page = page
        self.step = 0
        self.advance_calls = 0
        self.fields = [field.model_copy(deep=True) for field in _PAGES[page]]
        self.filled: dict[str, Any] = {}
        self.uploads: list[tuple[str, str]] = []
        self.validation_errors: list[str] = []
        self.opened: list[str] = []
        self.closed = False

    async def open(self, url: str) -> None:
        self.opened.append(url)

    async def has_active_page(self) -> bool:
        return True

    async def has_final_submit(self) -> bool:
        return self.page in {"standard_form", "repeater_grows", "validation_errors"} or self.step >= 1

    async def read_job_posting(self, url: str) -> dict[str, Any]:
        return {"description": ""}

    async def enter_application_form(self, *, prefer_autofill: bool = True) -> bool:
        return True

    async def detect_blocker(self) -> str | None:
        return "captcha" if self.page == "blocked_captcha" else None

    async def detect_auth_screen(self) -> str | None:
        return "sign_in" if self.page == "auth_screen" and self.step == 0 else None

    async def switch_to_auth_mode(self, mode: str) -> bool:
        return True

    async def submit_create_account(self, email: str, password: str) -> tuple[str, str]:
        self.step = 1
        return "ok", ""

    async def submit_sign_in(self, email: str, password: str) -> tuple[str, str]:
        self.step = 1
        return "ok", ""

    async def submit_verification_code(self, code: str) -> tuple[str, str]:
        return "ok", ""

    async def open_verification_link(self, url: str) -> bool:
        return True

    async def extract_fields(self) -> list[FormField]:
        return [field.model_copy(deep=True) for field in self.fields]

    async def advance_step(self) -> bool:
        self.advance_calls += 1
        if self.page != "multi_step" or self.step >= 1:
            return False
        self.step = 1
        self.fields = [FormField(selector="#last", label="Last name", field_type="text", required=True)]
        return True

    async def get_validation_errors(self) -> list[str]:
        return list(self.validation_errors)

    async def expand_repeater_section(self, section_kind: str, target_count: int) -> int:
        existing = {field.section for field in self.fields if field.section}
        added = 0
        for index in range(target_count):
            section = f"{section_kind}_{index}"
            if section in existing:
                continue
            self.fields.extend(
                [
                    FormField(
                        selector=f"#{section}_title",
                        label="Job title",
                        field_type="text",
                        section=section,
                    ),
                    FormField(
                        selector=f"#{section}_company",
                        label="Company",
                        field_type="text",
                        section=section,
                    ),
                ]
            )
            added += 1
        return added

    async def fill(self, selector: str, value: str | bool | list[str]) -> None:
        self.filled[selector] = value
        for field in self.fields:
            if field.selector == selector:
                field.current_value = str(value)

    async def upload(self, selector: str, file_path: Path | str) -> None:
        self.uploads.append((selector, str(file_path)))

    async def capture_browser_login(self, site_key: str) -> None:
        return None

    async def close(self) -> None:
        self.closed = True
