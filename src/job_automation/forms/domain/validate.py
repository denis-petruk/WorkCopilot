"""Option matching and answer validation for whole-page answers. Pure functions: no I/O."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from job_automation.forms.domain.page import FormField


class OwnedAnswer(Protocol):
    """Anything that carries a Python-decided value (a resolver resolution satisfies this structurally)."""

    @property
    def value(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class ValidatedAnswers:
    accepted: dict[str, str]
    corrected: tuple[str, ...] = ()  # field ids whose model value was replaced by an owned value
    dropped: tuple[str, ...] = ()  # field ids only; values never leave this module


def _normal(text: str) -> str:
    return " ".join(text.split()).casefold()


def match_option(value: str, options: Sequence[str]) -> str | None:
    """Normalized exact match, else a unique normalized prefix. Never fuzzy."""
    wanted = _normal(value)
    if not wanted:
        return None
    for option in options:
        if _normal(option) == wanted:
            return option
    hits = [option for option in options if _normal(option).startswith(wanted)]
    return hits[0] if len(hits) == 1 else None


def validate_answers(
    fields: Sequence[FormField],
    answers: Mapping[str, str],
    owned: Mapping[str, OwnedAnswer],
) -> ValidatedAnswers:
    accepted: dict[str, str] = {}
    corrected: list[str] = []
    dropped: list[str] = []
    for field in fields:
        if field.id in owned:
            value = owned[field.id].value
            if value is None:
                dropped.append(field.id)
                continue
            model = answers.get(field.id)
            if model is not None and model != value:
                corrected.append(field.id)
            accepted[field.id] = value
            continue
        raw = answers.get(field.id)
        if raw is None:
            continue
        if field.kind in ("select", "radio") or field.options:
            chosen = match_option(raw, field.options)
            if chosen is None:
                dropped.append(field.id)
            else:
                accepted[field.id] = chosen
        else:
            text = raw.strip()
            if text:
                accepted[field.id] = text
            else:
                dropped.append(field.id)
    return ValidatedAnswers(accepted=accepted, corrected=tuple(corrected), dropped=tuple(dropped))
