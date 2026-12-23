"""Which posting titles to look for, built from the confirmed profile. Pure: 0 model calls, nothing leaves."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

# Seniority ranks of a title word; a title that names two levels counts as the lower one.
_LEVELS: Final[tuple[tuple[int, re.Pattern[str]], ...]] = (
    (0, re.compile(r"\b(?:intern|internship|co op)\b")),
    (1, re.compile(r"\b(?:junior|jr|entry level|new grad|graduate)\b")),
    (2, re.compile(r"\b(?:intermediate|mid|mid level)\b")),
    (3, re.compile(r"\b(?:senior|sr)\b")),
    (4, re.compile(r"\b(?:staff|lead)\b")),
    (5, re.compile(r"\b(?:principal|distinguished|fellow)\b")),
    (6, re.compile(r"\b(?:director|head of|vp|vice president|chief)\b")),
)
# (years below, highest rank still worth downloading); past the last row every rank stays.
_BANDS: Final = ((4, 2), (7, 3), (10, 4))

# family -> (title pattern over ``title_words``, skills that signal it, distinct skills needed)
_FAMILIES: Final[dict[str, tuple[re.Pattern[str], frozenset[str], int]]] = {
    "software": (
        re.compile(
            r"\b(?:(?:software|back ?end|full ?stack|python|application|web) (?:development )?"
            r"(?:engineer|developer)|software development engineer|swe"
            r"|(?:engineer|developer) (?:software|back ?end|full ?stack))\b"
        ),
        frozenset({"python", "java", "javascript", "typescript", "go", "golang", "c#", "c++", "rust", "ruby",
                   "fastapi", "django", "flask", "spring boot", "node.js", "react", "rest apis", "docker"}),
        2,
    ),
    "ai_ml": (
        re.compile(
            r"\b(?:(?:ai|ml|ai ml|machine learning|llm|genai|generative ai|applied ai|nlp|agent|agentic)"
            r" (?:software )?(?:engineer|developer)|applied (?:ai|ml|scientist)|machine learning scientist"
            r"|(?:engineer|developer) (?:ai|ml|machine learning))\b"
        ),
        frozenset({"machine learning", "deep learning", "llm", "large language models", "rag", "pytorch",
                   "tensorflow", "langchain", "langgraph", "nlp", "hugging face", "scikit-learn",
                   "prompt engineering", "ai agents"}),
        2,
    ),
    "data": (
        re.compile(r"\b(?:data (?:engineer|analyst|scientist)|analytics engineer|business intelligence)\b"),
        frozenset({"spark", "airflow", "dbt", "pandas", "etl", "tableau", "power bi", "snowflake", "sql"}),
        3,
    ),
    "frontend": (
        re.compile(r"\b(?:front ?end|ui) (?:engineer|developer)\b"),
        frozenset({"react", "vue", "angular", "css", "html", "next.js"}),
        3,
    ),
    "platform": (
        re.compile(r"\b(?:devops|site reliability|platform|infrastructure|cloud) engineer\b"),
        frozenset({"terraform", "kubernetes", "ansible", "ci/cd", "prometheus", "helm"}),
        3,
    ),
}
# Role nouns of other functions; one the person has held themselves is not excluded.
_EXCLUDED: Final[tuple[str, ...]] = (
    "account executive", "account manager", "sales engineer", "sales representative", "sales development",
    "sales manager", "recruiter", "talent acquisition", "marketing manager", "product manager",
    "program manager", "project manager", "customer success", "designer", "counsel", "attorney",
)
_TOO_BROAD: Final = frozenset(
    {"engineer", "developer", "analyst", "manager", "consultant", "specialist", "associate", "assistant",
     "coordinator", "intern", "founder", "owner", "lead"}
)  # fmt: skip


def title_words(title: str) -> str:
    """Case-folded words only, so ``Full-Stack`` and ``AI/ML`` compare as plain words (``c#``, ``c++`` stay)."""
    folded = unicodedata.normalize("NFKC", title).casefold()
    return " ".join(re.findall(r"[\w#+]+", folded))


def title_rank(title: str) -> int | None:
    words = title_words(title).replace("technical staff", "technical")  # "Member of Technical Staff" is no level
    return next((rank for rank, pattern in _LEVELS if pattern.search(words)), None)


def _own_phrase(title: str) -> str | None:
    """A held title without its level words and team suffix; None when what is left matches too much."""
    words = title_words(re.split(r"[,(|@]| [-–—] ", title)[0])
    for _, pattern in _LEVELS:
        words = pattern.sub(" ", words)
    words = " ".join(word for word in words.split() if word not in ("i", "ii", "iii", "iv"))
    return None if not words or words in _TOO_BROAD else words


@dataclass(frozen=True, slots=True)
class SearchPlan:
    families: tuple[str, ...]
    own_titles: tuple[str, ...]
    max_rank: int | None  # None = experience unknown, so no level is filtered
    excluded: tuple[str, ...]

    def accepts(self, title: str) -> bool:
        words = title_words(title)
        if self.max_rank is not None and (rank := title_rank(title)) is not None and rank > self.max_rank:
            return False
        if any(re.search(rf"\b{re.escape(noun)}\b", words) for noun in self.excluded):
            return False
        return any(_FAMILIES[name][0].search(words) for name in self.families) or any(
            re.search(rf"(?<!\S){re.escape(phrase)}(?!\S)", words) for phrase in self.own_titles
        )

    def describe(self) -> str:
        return ", ".join((*(name.replace("_", "/") for name in self.families), *self.own_titles))


LEVELS: Final = {"intern": 0, "junior": 1, "mid": 2, "senior": 3, "staff": 4}


def plan_from_titles(titles: Sequence[str], level: str, positions: Sequence[str]) -> SearchPlan:
    """The plan for titles a model proposed. A title that would match nearly everything is dropped."""
    own = tuple(dict.fromkeys(phrase for title in titles if (phrase := _own_phrase(title))))
    known = [title_words(title) for title in (*positions, *titles)]
    excluded = tuple(noun for noun in _EXCLUDED if not any(noun in title for title in known))
    return SearchPlan((), own, LEVELS[level], excluded)


def build_search_plan(positions: Sequence[str], skills: Sequence[str], total_months: int | None) -> SearchPlan:
    """Families come from held titles and skill clusters; held titles are always searched themselves."""
    held = [title_words(title) for title in positions]
    owned = {" ".join(skill.casefold().split()) for skill in skills}
    families = tuple(
        name
        for name, (pattern, cluster, needed) in _FAMILIES.items()
        if any(pattern.search(title) for title in held) or len(owned & cluster) >= needed
    )
    own = tuple(dict.fromkeys(phrase for title in positions if (phrase := _own_phrase(title))))
    rank: int | None = None
    if total_months is not None:
        rank = next((top for years, top in _BANDS if total_months < years * 12), 6)
        rank = max([rank, *(level for title in positions if (level := title_rank(title)) is not None)])
    excluded = tuple(noun for noun in _EXCLUDED if not any(noun in title for title in held))
    return SearchPlan(families, own, rank, excluded)
