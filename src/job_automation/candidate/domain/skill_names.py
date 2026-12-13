"""Port for skill-name identity so candidate code never imports the skills catalog."""

from __future__ import annotations

from typing import Protocol


def match_text(value: str) -> str:
    """Normalize identity keys without interpreting a title or name (shared by candidate and skill identity)."""
    return " ".join(value.casefold().split()).strip(" .,:;–—-")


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
