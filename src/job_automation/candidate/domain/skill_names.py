"""Port for skill-name identity so candidate code never imports the skills catalog."""

from __future__ import annotations

import re
from typing import Protocol

from job_automation.skills.domain.models import normalize_skill_name

_CONTROL_OR_PUA = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ue000-\uf8ff\U000f0000-\U0010ffff]")


def strip_control_glyphs(value: str) -> str:
    """Remove DEL, C0 controls (except whitespace), and Private Use Area glyphs."""
    return _CONTROL_OR_PUA.sub("", value)


def match_text(value: str) -> str:
    """Normalize identity keys without interpreting a title or name (shared by candidate and skill identity)."""
    return normalize_skill_name(strip_control_glyphs(value))


class SkillNames(Protocol):
    def key(self, name: str) -> str:
        """Identity key: names with equal keys are the same skill."""
        ...

    def known(self, name: str) -> bool:
        """True when the name (or an alias) is a catalog skill."""
        ...


class PlainSkillNames:
    """Default port: normalised text identity, no catalog."""

    def key(self, name: str) -> str:
        return match_text(name)

    def known(self, name: str) -> bool:
        return False
