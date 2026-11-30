"""Search query domain model and posting relevance/seniority rules."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from domain.candidate import CountryCode, Seniority
from domain.job import Job
from domain.matching import MatchReport
from domain.text import canonical_job_url, contains_whole_term

_GENERIC_TITLE_WORDS = frozenset(
    {
        "engineer",
        "engineering",
        "developer",
        "specialist",
        "analyst",
        "manager",
        "consultant",
        "associate",
        "coordinator",
        "lead",
        "senior",
        "junior",
        "entry",
        "intern",
        "internship",
        "staff",
        "principal",
        "technician",
        "assistant",
        "director",
        "representative",
        "supervisor",
        "officer",
        "advisor",
        "administrator",
    }
)

_SENIORITY_PATTERNS: dict[Seniority, re.Pattern[str]] = {
    "Intern": re.compile(
        r"\b(?:intern|internship|co-?op|student|summer analyst|practicum|externship|clinical placement)\b",
        re.IGNORECASE,
    ),
    "Entry": re.compile(
        r"\b(?:entry[- ]level|new grad(?:uate)?|graduate|early career|trainee|(?:1st|first)[- ]year apprentice)\b",
        re.IGNORECASE,
    ),
    "Junior": re.compile(r"\b(?:junior|jr\.?|apprentice)\b", re.IGNORECASE),
    "Mid": re.compile(r"\b(?:mid[- ]level|intermediate|journeyperson|journeyman|ii|level 2)\b", re.IGNORECASE),
    "Senior": re.compile(
        r"\b(?:senior|sr\.?|iii|level 3|"
        r"staff\s+(?:software|engineer\w*|developer|scientist|designer|researcher|product|security|data|platform|systems))\b",
        re.IGNORECASE,
    ),
    "Lead": re.compile(
        r"\b(?:lead|principal|director|vp|vice president|head of|chief|foreperson|foreman|master\s+\w+|"
        r"(?:solutions?|enterprise|software|systems?|cloud|data|security|network|ai|ml)\s+architect)\b",
        re.IGNORECASE,
    ),
}

_MIN_YEARS_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\+?\s*(?:-\s*\d+\s*|to\s*\d+\s*)?years?\s+(?:of\s+)?(?:relevant\s+|professional\s+|industry\s+)?experience\b",
    re.IGNORECASE,
)

_MAX_YEARS_BY_SENIORITY: dict[Seniority, float] = {
    "Intern": 1.0,
    "Entry": 2.0,
    "Junior": 3.0,
    "Mid": 7.0,
}

_EXCLUDED_BY_SENIORITY: dict[Seniority, tuple[Seniority, ...]] = {
    "Intern": ("Mid", "Senior", "Lead"),
    "Entry": ("Senior", "Lead"),
    "Junior": ("Senior", "Lead"),
    "Mid": ("Intern", "Lead"),
    "Senior": ("Intern", "Entry", "Junior"),
    "Lead": ("Intern", "Entry", "Junior"),
}


def _min_years_in_text(text: str) -> float | None:
    matches = [float(m.group(1)) for m in _MIN_YEARS_RE.finditer(text)]
    return min(matches) if matches else None


class SearchQuery(BaseModel):
    """Structured search parameters parsed from a user's natural-language job query."""

    role: str = Field(min_length=1, description="Normalized job title or profession to search for.")
    domain_keywords: list[str] = Field(
        default_factory=list,
        description=(
            "2-5 specific discipline/domain keywords that distinguish this role from generic titles "
            "(never generic words like 'engineer', 'developer', 'junior', or 'specialist')."
        ),
    )
    location: str | None = Field(default=None, description="City, province/state, or country if stated, else null.")
    country_code: CountryCode | None = Field(
        default=None,
        description="Two-letter country code ('CA' or 'US') inferred from the location, else null.",
    )
    seniority: Seniority | None = Field(
        default=None,
        description="Seniority level ONLY if explicitly mentioned in the query, else null.",
    )
    is_remote: bool = Field(
        default=False,
        description="True ONLY if the user explicitly requests remote jobs.",
    )

    def specific_keywords(self) -> list[str]:
        """Return specific domain terms from `domain_keywords` and non-generic words in `role`."""
        terms: list[str] = []
        for raw in self.domain_keywords:
            cleaned = " ".join(raw.strip().split())
            if cleaned and cleaned.casefold() not in _GENERIC_TITLE_WORDS:
                if cleaned.casefold() not in {t.casefold() for t in terms}:
                    terms.append(cleaned)
        for token in re.findall(r"[A-Za-z0-9+#.]+", self.role):
            if len(token) >= 2 and token.casefold() not in _GENERIC_TITLE_WORDS:
                if token.casefold() not in {t.casefold() for t in terms}:
                    terms.append(token)
        return terms

    def matches_seniority(self, title: str, description: str = "", job_level: str = "") -> bool:
        """Check whether a posting's title, job_level, and stated years fit `self.seniority`."""
        if self.seniority is None:
            return True

        header = f"{title} {job_level}".strip()
        if self.seniority == "Intern" and not _SENIORITY_PATTERNS["Intern"].search(header):
            return False

        for excluded in _EXCLUDED_BY_SENIORITY.get(self.seniority, ()):
            if _SENIORITY_PATTERNS[excluded].search(title):
                return False

        max_years = _MAX_YEARS_BY_SENIORITY.get(self.seniority)
        if max_years is not None and description:
            required_years = _min_years_in_text(description)
            if required_years is not None and required_years > max_years:
                return False

        return True

    def seniority_priority(self, title: str, job_level: str = "") -> int:
        """Return 0 if the posting explicitly matches `self.seniority`, else 1 (neutral)."""
        if self.seniority is None:
            return 1
        header = f"{title} {job_level}".strip()
        return 0 if _SENIORITY_PATTERNS[self.seniority].search(header) else 1

    def matches_posting(self, title: str, description: str = "", job_level: str = "") -> bool:
        """Return True if a scraped posting matches both discipline and seniority."""
        clean_title = " ".join((title or "").split())
        if not clean_title:
            return False

        if not self.matches_seniority(clean_title, description, job_level):
            return False

        if contains_whole_term(clean_title, self.role):
            return True

        keywords = self.specific_keywords()
        if not keywords:
            return True

        if any(contains_whole_term(clean_title, kw) for kw in keywords):
            return True

        if description:
            role_words = {w.casefold() for w in re.findall(r"[A-Za-z0-9]+", self.role) if len(w) >= 3}
            title_words = {w.casefold() for w in re.findall(r"[A-Za-z0-9]+", clean_title)}
            if role_words & title_words:
                desc_hits = sum(1 for kw in keywords if contains_whole_term(description, kw))
                if desc_hits >= min(2, len(keywords)):
                    return True

        return False


class RankedJob(BaseModel):
    """Job paired with its canonical URL and 1-100 deterministic fit score."""

    job: Job
    canonical_url: str = Field(min_length=1)
    fit_score: int = Field(ge=1, le=100)

    @classmethod
    def from_match(cls, *, job: Job, report: MatchReport) -> RankedJob:
        """Build a `RankedJob` from a `Job` and its `MatchReport` (`fit_score=report.score`)."""
        canonical = canonical_job_url(job.job_url) or (job.job_url or "").strip()
        if not canonical:
            raise ValueError("Cannot build RankedJob without a non-empty job.job_url.")
        return cls(job=job, canonical_url=canonical, fit_score=report.score)


class SkippedJob(BaseModel):
    """Persisted record of a job skipped during cleansing, review, or execution."""

    canonical_url: str = Field(min_length=1)
    reason: Literal["duplicate", "obvious_miss", "review_declined", "pipeline_error", "blocked"]
    detail: str = Field(min_length=1)
    metadata: dict[str, str] = Field(default_factory=dict)
