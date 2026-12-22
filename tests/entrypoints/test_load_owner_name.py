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
from job_automation.shared.errors import OwnerNameRequiredError, SendReviewRequiredError
from tests.support.offline import ExtractPort

_TITLE_FIRST = """Cloud Architect
Zephyrine Quillfeather
zephyrine.quillfeather@example.test | linkedin.com/in/zq-synthetic

Experience
Developer, Example Corp (2021 - 2024)
- Built services with Python
"""


class _Counting(ExtractPort):
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def invoke(self, request: Any, schema: Any) -> Any:
        self.sent.append(str(request.messages))
        assert "quillfeather" not in str(request.messages).casefold()
        return await super().invoke(request, schema)


def _setup(tmp_path: Path, text: str) -> tuple[AppSettings, Path, _Counting]:
    source = tmp_path / "resume.md"
    source.write_text(text, encoding="utf-8")
    return AppSettings(app_data_root=tmp_path / "data"), source, _Counting()


def test_nothing_is_sent_until_the_owner_gives_the_name(tmp_path: Path) -> None:
    settings, source, port = _setup(tmp_path, _TITLE_FIRST)
    with pytest.raises(OwnerNameRequiredError):
        app.load_resume(settings, source, llm_port=port, private_lines=())
    assert not port.sent
    asked: list[str] = []
    def answer(prompt: str) -> str:
        asked.append(prompt)
        return "Zephyrine Quillfeather" if "full name" in prompt else ""

    saved = app.load_resume(settings, source, llm_port=port, ask=answer, private_lines=())
    assert asked and port.sent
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
    saved = app.load_resume(settings, source, llm_port=port, private_lines=())
    state = SQLiteCandidateRepository(SQLiteDatabase(settings.app_data_root / "application.db")).get_active_candidate()
    assert state is not None and state[1] is not None
    fields = {gap.field_key for gap in state[1].gaps}
    assert {"personal_info.location.street", "personal_info.location.postal_code", "links"} <= fields
    assert "Missing:    street address, postal code, profile link, phone" in app.format_profile_summary(saved)
    nameless = saved.model_copy(update={"personal_info": saved.personal_info.model_copy(update={"first_name": None})})
    assert "Missing:    first name" in app.format_profile_summary(nameless)


def test_nothing_is_sent_until_the_owner_has_checked_the_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    text = (
        "Zephyrine Quillfeather\nzephyrine@example.test\n\nExperience\nDeveloper, Example Corp\n- Built Acme Widgets\n"
        "Interests\nKeeps bees with zephyrine@example.test\n"
    )
    settings, source, port = _setup(tmp_path, text)
    with pytest.raises(SendReviewRequiredError) as stop:
        app.load_resume(settings, source, llm_port=port)
    assert not port.sent and "- Built Acme Widgets" in stop.value.sent
    assert "zephyrine@example.test" in stop.value.withheld
    assert "zephyrine" not in " ".join(stop.value.sent).casefold()
    with pytest.raises(SendReviewRequiredError):
        app.load_resume(settings, source, llm_port=port, ask=lambda prompt: "q")
    assert not port.sent

    # A wrong number is asked again; a line is held back; a released one is shown again, masked, before sending.
    number = stop.value.sent.index("- Built Acme Widgets") + 1
    released = stop.value.withheld.index("Keeps bees with zephyrine@example.test") + 1
    capsys.readouterr()
    answers = iter(["99", f"+{released}", str(number)])
    app.load_resume(settings, source, llm_port=port, ask=lambda prompt: next(answers))
    out = capsys.readouterr().out
    assert out.count("This is what will be sent") == 2 and "Keeps bees with [EMAIL]" in out
    assert any("Keeps bees with [EMAIL]" in request for request in port.sent)
    assert all("Acme Widgets" not in request and "zephyrine" not in request.casefold() for request in port.sent)
