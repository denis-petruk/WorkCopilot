"""The one way the app asks a model something: a system text, the data in tags, and an answer of a given type."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final, TypeVar

from pydantic import BaseModel

from job_automation.shared.llm import (
    LLMContextOverflow,
    LLMMessage,
    LLMPort,
    LLMRequest,
    LLMSchemaError,
    ModelRole,
)

_T = TypeVar("_T", bound=BaseModel)
CONTEXT: Final = 16_384  # tokens of a request and its answer together
TIMEOUT_S: Final = 180.0
_SPARE: Final = 512  # for the shape of the answer, and the least an answer needs
_TAGS: Final = re.compile(
    r"<\s*(/?\s*(?:untrusted_\w+|facts|context|feedback|current|candidate|posting|system|assistant|user|instructions))"
    r"\b[^<>]*>", re.IGNORECASE,
)  # fmt: skip


def tag(name: str, text: str) -> str:
    """Wrap text in a delimiter tag; tag lookalikes inside it are defused so it cannot close its own block."""
    safe = _TAGS.sub(r"[\1]", text)
    return f"<{name}>\n{safe}\n</{name}>"


def room_for_answer(messages: Sequence[LLMMessage], most: int) -> int:
    """The tokens left for the answer, at 3.5 characters a token; too few is an error before anything is sent."""
    left = CONTEXT - _SPARE - sum(int(len(message.content) / 3.5) + 2 for message in messages)
    if left < min(most, _SPARE):
        raise LLMContextOverflow("llm:context_budget_insufficient")
    return min(most, left)


async def ask(
    llm: LLMPort, schema: type[_T], system: str, user: str, *, role: ModelRole, version: str, max_tokens: int,
    examples: Sequence[LLMMessage] = (), temperature: float = 0.0, tries: int = 2,
) -> _T:
    """An answer of the wrong shape is asked for once more, a little less literally."""
    messages = (LLMMessage(role="system", content=system), *examples, LLMMessage(role="user", content=user))
    room, failure = room_for_answer(messages, max_tokens), LLMSchemaError("llm:wrong_type")
    for attempt in range(tries):
        request = LLMRequest(
            messages=messages, prompt_version=version, model_role=role, max_tokens=room, timeout_s=TIMEOUT_S,
            temperature=temperature or 0.3 * attempt,
        )  # fmt: skip
        try:
            result = await llm.invoke(request, schema)
        except LLMSchemaError as exc:
            failure = exc
            continue
        if isinstance(result.parsed, schema):
            return result.parsed
    raise failure
