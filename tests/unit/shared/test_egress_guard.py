"""No known personal identifier leaves the machine in a model request (synthetic identity only)."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from typing import Any

import pytest
from pydantic import BaseModel

from job_automation.shared.egress import EgressGuard, Identifiers, has_placeholder, known_identifiers, mask
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import (
    LLMChatMessage,
    LLMMessage,
    LLMPriority,
    LLMRequest,
    LLMResult,
    LLMToolRequest,
    LLMToolResponse,
    ToolCallItem,
    UsageSnapshot,
)

_IDS = Identifiers(
    names=("Zephyrine Quillfeather", "Zephyrine", "Quillfeather"),
    emails=("zq.synthetic@example.test",),
    phones=("+1 (416) 555-0147",),
    streets=("12 Maple Street",),
    postal_codes=("M5V 2T6",),
    links=("https://www.linkedin.com/in/zq-synthetic-profile", "https://github.com/zqcodes"),
)
_PRIVATE = (
    "zephyrine", "quillfeather", "zq.synthetic", "555-0147", "5550147", "maple", "m5v", "zq-synthetic",
    "zqcodes", "someone@else.test", "212",
)
_DIRTY = (
    "Zephyrine Quillfeather / QUILLFEATHER / zephyrine quillfeather\n"
    "zq.synthetic@example.test | 4165550147 | 416.555.0147 | +1-416-555-0147\n"
    "12 Maple St., Toronto M5V2T6 linkedin.com/in/zq-synthetic-profile @zqcodes\n"
    "https://github.com/zqcodes/thing someone@else.test (212) 555 0199"
)
_FACTS = "Software Engineer at Example Corp (2021-03 – 2024-06), University of Testland, 2019. Shipped 4165 jobs."


class _Out(BaseModel):
    ok: bool = True


class _Port:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.sent.append(request.prompt + json.dumps([m.content for m in request.messages]))
        return LLMResult(request_id=request.request_id, parsed=schema(), model_name="m", usage=UsageSnapshot())

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        self.sent.append(
            json.dumps([(m.content, [c.arguments for c in m.tool_calls]) for m in request.messages])
        )
        return LLMToolResponse(content="done", tool_calls=())


def _request(system: str, user: str) -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("r"), schema_name="_Out", model_role="MODEL_WRITER", priority=LLMPriority.TAILORING,
        max_tokens=10, timeout_s=1,
        messages=(LLMMessage(role="system", content=system), LLMMessage(role="user", content=user)),
    )  # fmt: skip


def _guard(port: _Port, rows: list[dict[str, Any]], ids: Identifiers = _IDS) -> EgressGuard:
    return EgressGuard(port, lambda: ids, record=rows.append)


def test_dirty_system_and_user_text_is_masked_and_only_counts_are_recorded() -> None:
    port, rows = _Port(), list[dict[str, Any]]()
    asyncio.run(_guard(port, rows).invoke(_request(_DIRTY, _DIRTY), _Out))
    sent = port.sent[0].casefold()
    assert not [p for p in _PRIVATE if p in sent]
    for placeholder in ("[name]", "[email]", "[phone]", "[address]", "[postal_code]", "[link]", "[handle]"):
        assert placeholder in sent
    (row,) = rows
    assert row["event"] == "egress.masked" and row["count"] > 10
    assert set(row["kinds"].split(",")) == {"name", "email", "phone", "address", "postal_code", "link", "handle"}
    # Compare whole values: a random id or timestamp can contain three digits such as "212" by chance.
    words = set(re.split(r"[^\w@.-]+", json.dumps(row).casefold()))
    assert not [p for p in _PRIVATE if p in words or (len(p) > 3 and p in json.dumps(row).casefold())]


def test_tool_arguments_and_tool_results_are_masked() -> None:
    port, rows = _Port(), list[dict[str, Any]]()
    request = LLMToolRequest(
        prompt_id="p", prompt_version="1", tools=(),
        messages=(
            LLMChatMessage(role="system", content="You help Zephyrine."),
            LLMChatMessage(role="assistant", content="", tool_calls=(
                ToolCallItem(id="1", name="fill", arguments={"a": {"f1": "Quillfeather", "f2": ["416 555 0147"]}}),
            )),
            LLMChatMessage(role="tool", content='{"label": "Signed in as zq.synthetic@example.test"}',
                           tool_call_id="1"),
        ),
    )  # fmt: skip
    _guard(port, rows).invoke_tools(request)
    assert not [p for p in _PRIVATE if p in port.sent[0].casefold()]
    assert rows[0]["count"] == 4


def test_clean_text_with_employers_titles_schools_and_dates_is_untouched() -> None:
    port, rows = _Port(), list[dict[str, Any]]()
    guard = _guard(port, rows)
    asyncio.run(guard.invoke(_request("Rules.", _FACTS), _Out))
    assert _FACTS.split(",")[0] in port.sent[0] and "4165 jobs" in port.sent[0]
    assert rows == [] and guard.masked == 0


def test_emails_and_phones_are_masked_with_no_known_identity() -> None:
    port, rows = _Port(), list[dict[str, Any]]()
    asyncio.run(_guard(port, rows, Identifiers()).invoke(_request("s", "a@b.test (212) 555-0199"), _Out))
    assert "a@b.test" not in port.sent[0] and "555-0199" not in port.sent[0]


def test_identifiers_known_only_to_the_current_call_are_masked_too() -> None:
    port, rows = _Port(), list[dict[str, Any]]()
    with known_identifiers(Identifiers(names=("Ottilie",))):
        asyncio.run(_guard(port, rows, Identifiers()).invoke(_request("s", "Ottilie built it"), _Out))
    asyncio.run(_guard(port, rows, Identifiers()).invoke(_request("s", "Ottilie built it"), _Out))
    assert "Ottilie" not in port.sent[0] and "Ottilie" in port.sent[1]


def test_a_common_word_name_masks_the_name_not_the_prose() -> None:
    port, rows = _Port(), list[dict[str, Any]]()
    asyncio.run(_guard(port, rows, Identifiers(names=("Will",))).invoke(_request("s", "Will will ship."), _Out))
    assert port.sent[0].count("[NAME] will ship.") >= 1


def test_identity_provider_failure_sends_nothing() -> None:
    port = _Port()

    def broken() -> Identifiers:
        raise OSError("no database")

    with pytest.raises(OSError, match="no database"):
        asyncio.run(EgressGuard(port, broken).invoke(_request("s", "u"), _Out))
    assert port.sent == []


@pytest.mark.parametrize("text", ["[NAME]", "I am [HANDLE].", "[REDACTED_CONTACT]", "see [URL_1]"])
def test_placeholders_are_recognised(text: str) -> None:
    assert has_placeholder(text) and not has_placeholder("[1] arrays [x] names")


@pytest.mark.parametrize(
    "glued",
    [
        "Zephyrine QuillfeatherToronto", "ZephyrineQuillfeather", "Quillfeatheralex@example.test",
        "Quillfeather416-555-0147", "DeveloperZephyrine", "QUILLFEATHERPage 2", "Quillfeathersoftware",
        "github.com/zq-syntheticSoftware",
    ],
)  # fmt: skip
def test_identifiers_are_masked_when_pdf_text_runs_words_together(glued: str) -> None:
    known = Identifiers(
        names=("Zephyrine Quillfeather", "Zephyrine", "Quillfeather"), phones=("416-555-0147",),
        links=("github.com/zq-synthetic",),
    )  # fmt: skip
    clean = mask(glued, known)[0].casefold()
    for private in ("zephyrine", "quillfeather", "555-0147", "zq-synthetic"):
        assert private not in clean, clean


def test_a_short_name_stays_a_whole_word() -> None:
    known = Identifiers(names=("Will Ng", "Will", "Ng"))
    assert mask("Willing to mentor; building things.", known) == ("Willing to mentor; building things.", Counter())
    assert "Will" not in mask("WillToronto, ON", known)[0]
