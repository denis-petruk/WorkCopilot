"""``load`` asks for the name before any model call, and shows what is still missing (synthetic)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.candidate.domain.identity import candidate_identifiers
from job_automation.entrypoints import app
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import OwnerNameRequiredError
from tests.entrypoints.test_terminal_app import _FakeExtractPort

_TITLE_FIRST = """Cloud Architect
Zephyrine Quillfeather
zephyrine.quillfeather@example.test | linkedin.com/in/zq-synthetic

Experience
Developer, Example Corp (2021 - 2024)
- Built services with Python
"""


class _Counting(_FakeExtractPort):
    calls = 0

    async def invoke(self, request: Any, schema: Any) -> Any:
        self.calls += 1
        assert "quillfeather" not in str(request.messages).casefold()
        return await super().invoke(request, schema)


def _setup(tmp_path: Path, text: str) -> tuple[AppSettings, Path, _Counting]:
    source = tmp_path / "resume.md"
    source.write_text(text, encoding="utf-8")
    return AppSettings(app_data_root=tmp_path / "data"), source, _Counting()


def test_nothing_is_sent_until_the_owner_gives_the_name(tmp_path: Path) -> None:
    settings, source, port = _setup(tmp_path, _TITLE_FIRST)
    with pytest.raises(OwnerNameRequiredError):
        app.load_resume(settings, source, llm_port=port)
    assert port.calls == 0
    asked: list[str] = []
    def answer(prompt: str) -> str:
        asked.append(prompt)
        return "Zephyrine Quillfeather"

    saved = app.load_resume(settings, source, llm_port=port, ask=answer)
    assert asked and port.calls > 0
    info = saved.personal_info
    assert (info.first_name, info.last_name) == ("Zephyrine", "Quillfeather")
    # The stored profile is what every later call is masked with.
    stored = SQLiteCandidateRepository(SQLiteDatabase(settings.app_data_root / "application.db")).get_active_candidate()
    assert stored is not None
    known = candidate_identifiers(stored[0])
    assert "Zephyrine Quillfeather" in known.names and known.emails == ("zephyrine.quillfeather@example.test",)
    assert any("zq-synthetic" in link for link in known.links)


def test_a_missing_address_and_link_are_listed_for_correction(tmp_path: Path) -> None:
    text = "Zephyrine Quillfeather\nzephyrine@example.test\n\nExperience\nDeveloper, Example Corp\n- Python\n"
    settings, source, port = _setup(tmp_path, text)
    saved = app.load_resume(settings, source, llm_port=port)
    state = SQLiteCandidateRepository(SQLiteDatabase(settings.app_data_root / "application.db")).get_active_candidate()
    assert state is not None and state[1] is not None
    fields = {gap.field_key for gap in state[1].gaps}
    assert {"personal_info.location.street", "personal_info.location.postal_code", "links"} <= fields
    assert "Missing:    street address, postal code, profile link, phone" in app.format_profile_summary(saved)
    nameless = saved.model_copy(update={"personal_info": saved.personal_info.model_copy(update={"first_name": None})})
    assert "Missing:    first name" in app.format_profile_summary(nameless)


def test_the_load_command_takes_the_name_as_an_option() -> None:
    for command in (["load", "r.pdf"], ["start", "r.pdf"], ["ingest", "--resume-file", "r.pdf"]):
        assert app.build_parser().parse_args([*command, "--name", "Zephyrine Quillfeather"]).name
