"""Candidate domain models, shared enums, and person-first business rules."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

from domain.application import ProfileFieldKey, ProfileFieldPrompt, is_hard_pii_question
from domain.text import NUMBER_RE, extract_compensation_spread, normalize_text

if TYPE_CHECKING:
    from domain.job import Compensation

# --- Regions & Enums ---------------------------------------------------------

CountryCode = Literal["CA", "US"]

CanadianProvince = Literal[
    "AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT",
]

USState = Literal[
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL",
    "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME",
    "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH",
    "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI",
    "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI",
    "WY",
]

Seniority = Literal["Intern", "Entry", "Junior", "Mid", "Senior", "Lead"]

EmploymentType = Literal[
    "Full-time",
    "Part-time",
    "Contract",
    "Temporary",
    "Seasonal",
    "Casual",
    "Per Diem",
    "Apprenticeship",
    "Internship",
    "Co-op",
    "Freelance",
]

WorkMode = Literal["Remote", "Hybrid", "Onsite"]

EducationLevel = Literal[
    "Current",
    "High School",
    "Certificate",
    "Diploma",
    "Associate",
    "Bachelor",
    "Master",
    "Doctorate",
]

EDUCATION_RANK: dict[EducationLevel, int] = {
    "Current": 1,
    "High School": 1,
    "Certificate": 2,
    "Diploma": 2,
    "Associate": 2,
    "Bachelor": 3,
    "Master": 4,
    "Doctorate": 5,
}

_CERT_MARKER_RE = re.compile(
    r"\b(?:certif\w*|licen[cs]e\w*|red seal|diploma|degree|registered\s+with|board[- ]certified)\b",
    re.IGNORECASE,
)
_CERT_SUFFIX_STRIP_RE = re.compile(
    r"\b(?:certifications?|certificates?|licen[cs]es?|registrations?|designations?|tickets?|cards?)\b",
    re.IGNORECASE,
)
_OR_SPLIT_RE = re.compile(r"\s+(?:or|/)\s+", re.IGNORECASE)
_SKILL_EQUIVALENT_GROUPS: tuple[frozenset[str], ...] = (
    # Universal office & business tools
    frozenset({"excel", "ms excel", "microsoft excel"}),
    frozenset({"word", "ms word", "microsoft word"}),
    frozenset({"powerpoint", "ms powerpoint", "microsoft powerpoint"}),
    frozenset({"microsoft office", "ms office", "office 365", "microsoft 365"}),
    # Healthcare, trades & operations
    frozenset({"cpr", "cardiopulmonary resuscitation"}),
    frozenset({"first aid", "standard first aid"}),
    frozenset({"preventive maintenance", "preventative maintenance"}),
    frozenset({"blueprint reading", "reading blueprints"}),
    # Finance & accounting
    frozenset({"accounts payable", "a/p"}),
    frozenset({"accounts receivable", "a/r"}),
    frozenset({"profit and loss", "p&l"}),
    # Engineering & software
    frozenset({"postgresql", "postgres"}),
    frozenset({"kubernetes", "k8s"}),
    frozenset({"node.js", "nodejs", "node"}),
    frozenset({"react", "react.js", "reactjs"}),
    frozenset({"next.js", "nextjs"}),
    frozenset({"vue", "vue.js", "vuejs"}),
    frozenset({"express", "express.js", "expressjs"}),
    frozenset({
        "rest api", "rest apis", "restful api", "restful apis",
        "rest api design", "rest api integration", "rest api development",
    }),
    frozenset({"golang", "go"}),
    frozenset({"ci/cd", "ci/cd pipelines", "continuous integration", "continuous delivery"}),
    frozenset({"data modeling", "database schema design", "schema design", "normalized database schema design"}),
    frozenset({"data pipelines", "etl pipelines", "etl"}),
    frozenset({
        "llm", "llms", "large language model", "large language models",
        "llm integration", "openai api", "generative ai", "genai", "gen ai",
    }),
    frozenset({
        "ai agent", "ai agents", "agentic workflow", "agentic workflows",
        "agentic workflow design", "agent orchestration", "ai agent building", "multi-step tool use",
    }),
)
_MONTHS: dict[str, int] = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_YEAR_MONTH_RE = re.compile(r"(?:([A-Za-z]{3,9})\.?\s+)?((?:19|20)\d{2})")
_ISO_YM_RE = re.compile(r"((?:19|20)\d{2})-(\d{1,2})")


def _word_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9+#.]+", normalize_text(text))


def _is_initialism_pair(short: str, phrase: str) -> bool:
    """Return True if `short` (e.g. 'rn', 'ml', 'fp&a', 'p&l', 'a/p') is the exact initialism of `phrase`."""
    compact = re.sub(r"[&/]", "", short)
    if not (2 <= len(compact) <= 6 and compact.isalpha()):
        return False
    if not re.fullmatch(r"[a-z&/]+", short):
        return False
    words = [w for w in re.findall(r"[a-z]+", phrase) if w not in {"of", "and", "the", "for", "in", "to"}]
    if len(words) != len(compact):
        return False
    return "".join(w[0] for w in words) == compact


def _canonical_skill_stem(name: str) -> str:
    """Normalize common `.js` and plural-`s` suffixes for conservative alias comparison."""
    cleaned = re.sub(r"\.js\b", "js", name)
    if len(cleaned) > 4 and cleaned.endswith("s") and not cleaned.endswith(("ss", "us", "is", "js")):
        cleaned = cleaned[:-1]
    return cleaned


def _skill_variants(norm_name: str) -> set[str]:
    """Extract conservative variants from parenthetical qualifiers/examples and slash-joined pairs."""
    if not norm_name:
        return set()
    variants: set[str] = {norm_name}
    if "(" in norm_name:
        base = re.sub(r"\s*\([^)]*\)", "", norm_name).strip()
        if base:
            variants.add(base)
        for inner in re.findall(r"\(([^)]*)\)", norm_name):
            cleaned = re.sub(r"^(?:e\.?g\.?|i\.?e\.?|such as|like|including)\s*,?\s*", "", inner.strip())
            for part in re.split(r"\s*(?:,|;|/|\band\b|\bor\b)\s*", cleaned):
                part = part.strip()
                if len(part) >= 2:
                    variants.add(part)
    if "/" in norm_name:
        for part in norm_name.split("/"):
            part = part.strip()
            if len(part) >= 3:
                variants.add(part)
    return variants


def _are_equivalent_skills(a: str, b: str) -> bool:
    """Return True if normalized skill names `a` and `b` belong to the same canonical synonym set."""
    if _canonical_skill_stem(a) == _canonical_skill_stem(b):
        return True
    return any(a in group and b in group for group in _SKILL_EQUIVALENT_GROUPS)


def _has_whole_phrase(haystack: str, needle: str) -> bool:
    """Return True when `needle` appears as complete word tokens inside `haystack`."""
    h_tokens = _word_tokens(haystack)
    n_tokens = _word_tokens(needle)
    if not n_tokens or len(n_tokens) >= len(h_tokens):
        return False
    span = len(n_tokens)
    return any(h_tokens[i : i + span] == n_tokens for i in range(len(h_tokens) - span + 1))


def _parse_year_month(raw: str, *, default_month: int, today: date) -> int | None:
    """Convert a résumé date string into a monotonic month index (year * 12 + month - 1)."""
    cleaned = normalize_text(raw)
    if not cleaned:
        return None
    if any(tok in cleaned for tok in ("present", "current", "now")):
        return today.year * 12 + (today.month - 1)
    iso = _ISO_YM_RE.search(cleaned)
    if iso:
        year, month = int(iso.group(1)), max(1, min(12, int(iso.group(2))))
        return year * 12 + (month - 1)
    match = _YEAR_MONTH_RE.search(cleaned)
    if not match:
        return None
    month = _MONTHS.get((match.group(1) or "").casefold(), default_month)
    year = int(match.group(2))
    return year * 12 + (month - 1)


# --- Contact & Authorization -------------------------------------------------


class Location(BaseModel):
    """Geographic location and optional street address."""

    street_number: int | None = Field(default=None, description="Street number only if explicitly written.")
    street_name: str | None = Field(default=None, description="Street name only if explicitly written.")
    apartment: str | None = Field(
        default=None, description="Apartment, unit, or suite number only if explicitly written."
    )
    city: str | None = Field(default=None, description="City name if stated.")
    province: CanadianProvince | USState | None = Field(
        default=None,
        description="Two-letter Canadian province/territory or US state abbreviation inferred from the location.",
    )
    country_code: CountryCode | None = Field(
        default=None,
        description="Two-letter ISO country code ('CA' or 'US') inferred from the city, province, or state.",
    )
    postal_code: str | None = Field(default=None, description="Postal or ZIP code only if explicitly written.")

    @property
    def street_address(self) -> str | None:
        """Formatted street address built from `street_number` and `street_name` when present."""
        name = (self.street_name or "").strip()
        if self.street_number is not None and name:
            prefix = str(self.street_number)
            return name if name.startswith(prefix) else f"{prefix} {name}"
        return name or None

    @property
    def display_line(self) -> str:
        """Return a compact 'City, PROV' label used for duplicate-matching fingerprints."""
        parts = [(self.city or "").strip(), str(self.province or "").strip()]
        return ", ".join(part for part in parts if part)


class SocialLink(BaseModel):
    """External profile, portfolio, or social URL."""

    link: str = Field(description="Full URL from the résumé text or extracted hyperlinks.")
    website_name: str = Field(description="Platform or site name (e.g. GitHub, LinkedIn, Personal Site).")
    purpose: Literal["Portfolio", "Profile", "Social"]


class WorkAuthorization(BaseModel):
    """Country-level work authorization and sponsorship status."""

    country_code: CountryCode
    authorized: bool
    sponsorship_required: bool | None = None
    permit_label: str | None = None


class CandidateDemographics(BaseModel):
    """Optional self-identified EEO/demographic profile answers persisted locally (0600)."""

    gender: str | None = None
    race_ethnicity: str | None = None
    veteran_status: str | None = None
    disability_status: str | None = None
    visual_minority: str | None = None
    indigenous_status: str | None = None


class CandidateInterestInference(BaseModel):
    """Bounded LLM-inferred domain interests normalized and deduplicated."""

    candidate_interests: list[str] = Field(default_factory=list, max_length=24)

    @field_validator("candidate_interests")
    @classmethod
    def normalize_unique(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        cleaned: list[str] = []
        for item in value:
            norm = " ".join(item.strip().split())
            if not norm:
                continue
            key = norm.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(norm)
        return cleaned


class ParsedResume(Protocol):
    """Structural protocol for parsed résumé inputs accepted by `Candidate.from_parsed_resume`."""

    sha256: str
    text: str
    links: Sequence[str]




# --- Skills & Career History -------------------------------------------------


class Skill(BaseModel):
    """Individual technical, tool, or domain skill."""

    name: str = Field(min_length=1, description="Concise canonical skill name (1-3 words).")
    status: Literal["Confirmed", "Missing"] = Field(
        default="Confirmed",
        description="Use 'Confirmed' for every skill evidenced in the résumé.",
    )

    def normalized_name(self) -> str:
        return normalize_text(self.name)

    def matches(self, target: str) -> bool:
        """Conservative confirmed match: exact name, synonym, parenthetical/slash variant, or initialism."""
        if self.status == "Missing":
            return False
        a = self.normalized_name()
        b = normalize_text(target)
        if not a or not b:
            return False
        if _CERT_MARKER_RE.search(b) and not _CERT_MARKER_RE.search(a):
            return False
        for av in _skill_variants(a):
            for bv in _skill_variants(b):
                if (
                    av == bv
                    or _are_equivalent_skills(av, bv)
                    or _is_initialism_pair(av, bv)
                    or _is_initialism_pair(bv, av)
                ):
                    return True
        return False

    def is_related(self, target: str) -> bool:
        """Return True if `target` is ambiguously related via whole-word containment (requires review)."""
        if self.status == "Missing" or self.matches(target):
            return False
        a = self.normalized_name()
        b = normalize_text(target)
        if not a or not b:
            return False
        if _CERT_MARKER_RE.search(b) and not _CERT_MARKER_RE.search(a):
            return False
        return _has_whole_phrase(b, a) or _has_whole_phrase(a, b)


class Outcome(BaseModel):
    """Quantified result achieved in a role or project."""

    numeric: int | float = Field(description="Numeric value of the metric.")
    change_type: Literal["rise", "decrease", "achieved"] = Field(
        description=(
            "'rise' for increases/improvements, 'decrease' for reductions, "
            "'achieved' for absolute scale/targets."
        )
    )
    skill: str = Field(min_length=1, description="Primary skill, competency, or tool responsible for this outcome.")
    evaluation_type: str | None = Field(
        default=None,
        description="Unit or measure (e.g. '%', '$', 'patients', 'students', 'clients', 'hours', 'ms', 'x') if stated.",
    )
    process: str = Field(min_length=1, description="Concise description of what was done, improved, or delivered.")

    def numeric_str(self) -> str:
        if isinstance(self.numeric, float) and self.numeric.is_integer():
            return str(int(self.numeric))
        return str(self.numeric)


def _compute_relevance_score(
    skills: Sequence[Skill],
    outcomes: Sequence[Outcome],
    texts: Sequence[str],
    matched_skills: Sequence[str],
    *,
    required_skills: Sequence[str] = (),
    preferred_skills: Sequence[str] = (),
    responsibilities: Sequence[str] = (),
) -> int:
    """Weighted relevance: 3x required skills, 1x preferred/matched, +2 quantified outcomes, +resp overlap."""
    if required_skills or preferred_skills:
        score = 3 * sum(any(s.matches(r) for s in skills) for r in set(required_skills))
        score += sum(any(s.matches(p) for s in skills) for p in set(preferred_skills))
    else:
        score = sum(any(s.matches(m) for s in skills) for m in set(matched_skills))
    if outcomes:
        score += 2
    if responsibilities:
        resp_tokens = {w for r in responsibilities for w in _word_tokens(r) if len(w) >= 4}
        item_tokens = {w for t in texts for w in _word_tokens(t) if len(w) >= 4}
        score += min(3, len(resp_tokens & item_tokens))
    return score


class Experience(BaseModel):
    """Work experience entry representing a real role, clinical placement, or apprenticeship."""

    company: str = Field(min_length=1, description="Employer, hospital, school, firm, or organization name.")
    title: str = Field(min_length=1, description="Job title or role held.")
    employment_type: EmploymentType | None = Field(default=None, description="Employment type if stated or clear.")
    start: str = Field(default="", description="Start date as written.")
    end: str = Field(default="", description="End date or 'Present' as written.")
    location: str = Field(default="", description="Role location if stated.")
    skills: list[Skill] = Field(
        default_factory=list,
        description=(
            "Every concrete domain competency, clinical/trade procedure, regulatory standard, "
            "equipment, software, or methodology used in this role."
        ),
    )
    outcomes: list[Outcome] = Field(
        default_factory=list,
        description="Every quantified metric or measurable result achieved in this role.",
    )
    key_takeaways: list[str] = Field(
        default_factory=list,
        description="Concise factual takeaways of responsibilities and deliverables, written without bullet symbols.",
    )

    def relevance_score(
        self,
        matched_skills: Sequence[str],
        *,
        required_skills: Sequence[str] = (),
        preferred_skills: Sequence[str] = (),
        responsibilities: Sequence[str] = (),
    ) -> int:
        """Weighted relevance: 3x required skills, 1x preferred/matched, +2 quantified outcomes, +resp overlap."""
        return _compute_relevance_score(
            self.skills,
            self.outcomes,
            (*self.key_takeaways, self.title),
            matched_skills,
            required_skills=required_skills,
            preferred_skills=preferred_skills,
            responsibilities=responsibilities,
        )


class Project(BaseModel):
    """Notable project, clinical rotation/practicum, campaign, case study, audit, or initiative."""

    name: str = Field(min_length=1, description="Project, rotation, campaign, case study, or initiative name.")
    link: str | None = Field(default=None, description="Portfolio, publication, or project URL if present.")
    skills: list[Skill] = Field(
        default_factory=list,
        description="Every concrete competency, procedure, tool, standard, or method demonstrated.",
    )
    outcomes: list[Outcome] = Field(
        default_factory=list,
        description="Every quantified metric or measurable result from this initiative.",
    )
    key_takeaways: list[str] = Field(
        default_factory=list,
        description="Concise factual takeaways of what was delivered and why, written without bullet symbols.",
    )

    def relevance_score(
        self,
        matched_skills: Sequence[str],
        *,
        required_skills: Sequence[str] = (),
        preferred_skills: Sequence[str] = (),
        responsibilities: Sequence[str] = (),
    ) -> int:
        """Weighted relevance: 3x required skills, 1x preferred/matched, +2 quantified outcomes, +resp overlap."""
        return _compute_relevance_score(
            self.skills,
            self.outcomes,
            (*self.key_takeaways, self.name),
            matched_skills,
            required_skills=required_skills,
            preferred_skills=preferred_skills,
            responsibilities=responsibilities,
        )


class Education(BaseModel):
    """Academic, vocational, college, or trade school credential."""

    school: str = Field(min_length=1, description="School, college, trade institute, or university name.")
    level: EducationLevel | None = Field(
        default=None,
        description=(
            "Credential tier: 'Current' if in progress, else High School/Certificate/Diploma/"
            "Associate/Bachelor/Master/Doctorate."
        ),
    )
    degree: str = Field(
        default="",
        description="Credential title ONLY (without the major/specialization).",
    )
    field_of_study: str = Field(
        default="",
        description="Major, specialization, or academic discipline ONLY (separate from degree title).",
    )
    start: str = Field(default="", description="Start date if stated.")
    end: str = Field(default="", description="Graduation or expected end date if stated.")


class Certification(BaseModel):
    """Certification, license, or completed training course."""

    name: str = Field(min_length=1, description="Certification or course name.")
    date_achieved: str = Field(default="", description="Year or month/year when achieved, if stated.")
    description: str = Field(
        default="",
        description="Brief factual description of the issuer and what was built or learned.",
    )


# --- Root Candidate Model ----------------------------------------------------


def normalize_question_key(value: str) -> str:
    """Canonical key shared by user-provided custom questions."""
    return re.sub(r"[^\w]+", "_", value.strip().casefold()).strip("_")


_DECLINE_ANSWER_RE = re.compile(
    r"\b(?:prefer\s+not|decline|do\s+not\s+wish|don't\s+wish|choose\s+not|not\s+to\s+say)\b",
    re.IGNORECASE,
)


class LearnedFieldAnswer(BaseModel):
    question_key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    value: str | bool | list[str]
    updated_at: str

    @field_validator("question_key", "label", mode="before")
    @classmethod
    def normalize_required(cls, value: str, info: Any) -> str:
        return normalize_question_key(value) if info.field_name == "question_key" else " ".join(value.split())


class Candidate(BaseModel):
    """Complete profile of the candidate as a person and professional."""

    first_name: str
    middle_name: str | None = Field(default=None, description="Middle name or initial only if explicitly written.")
    last_name: str
    seniority: Seniority | None = Field(
        default=None,
        description="Overall career level inferred from roles and chronology.",
    )
    location: Location | None = None
    phone_number: str | None = None
    email: str | None = None
    social_links: list[SocialLink] = Field(default_factory=list)
    experience: list[Experience] = Field(
        default_factory=list,
        description="All work experience entries in the résumé.",
    )
    projects: list[Project] = Field(
        default_factory=list,
        description=(
            "All notable projects, clinical rotations/practicums, campaigns, case studies, "
            "audits, volunteer initiatives, or capstones in the résumé."
        ),
    )
    education: list[Education] = Field(
        default_factory=list,
        description="All education entries in the résumé.",
    )
    skills: list[Skill] = Field(
        default_factory=list,
        description="Complete deduplicated list of all skills from the skills section, roles, and projects.",
    )
    certifications: list[Certification] = Field(
        default_factory=list,
        description="All certifications, licenses, or completed courses in the résumé.",
    )
    languages: list[str] = Field(default_factory=list)
    interests: list[str] = Field(
        default_factory=list,
        description="Professional domains or personal interests mentioned in the résumé.",
    )
    work_authorizations: list[WorkAuthorization] = Field(
        default_factory=list,
        description="Populate ONLY if legal work authorization or sponsorship status is explicitly stated.",
    )
    demographics: CandidateDemographics = Field(
        default_factory=CandidateDemographics,
        description="Optional self-identified demographic answers supplied by the user overlay.",
    )
    desired_compensation: Compensation | None = Field(
        default=None,
        description="Optional candidate salary/hourly target supplied by the user overlay.",
    )
    work_mode_preference: WorkMode | None = Field(
        default=None,
        description="Explicit remote/hybrid/onsite preference if stated in the résumé.",
    )
    referrals: dict[str, str] = Field(
        default_factory=dict,
        description="Normalized employer name -> referrer name when the candidate lists a referral.",
    )
    current_obligations: list[str] = Field(
        default_factory=list,
        description="Explicit current-job obligations or non-compete commitments supplied by the candidate.",
    )
    background_check_willingness: Literal["yes", "refuse"] = Field(
        default="yes",
        description="Willingness to complete a background check; 'refuse' selects a decline option.",
    )
    learned_answers: dict[str, LearnedFieldAnswer] = Field(default_factory=dict)

    def apply_single_answer(self, prompt: ProfileFieldPrompt, raw_value: str) -> Candidate:
        """Return a validated aggregate with one explicit user answer applied."""
        if is_hard_pii_question(prompt.key, prompt.label, prompt.selector):
            raise ValueError("Hard-PII and background-check answers must not be persisted")
        key = normalize_question_key(prompt.key)
        value = raw_value.strip()
        if not key or not value or value.casefold() == "skip":
            raise ValueError("A nonempty question key and answer are required")
        bool_value = True if value.casefold() in {"yes", "true", "1"} else (
            False if value.casefold() in {"no", "false", "0"} else None
        )
        if key in {"work_authorization_ca", "work_authorization_us"}:
            key, updates = self._single_work_auth_updates(prompt, key, bool_value)
        elif key in CandidateDemographics.model_fields and _DECLINE_ANSWER_RE.search(value):
            # An auto-selected EEO decline is a learned form answer, not a self-identified fact.
            updates = {}
        else:
            updates = self._single_profile_updates(key, value)
        answers = dict(self.learned_answers)
        answers[key] = LearnedFieldAnswer(
            question_key=key,
            label=prompt.label,
            value=bool_value if bool_value is not None and (
                prompt.field_type == "checkbox" or key.startswith("work_authorization_")
            ) else value,
            updated_at=datetime.now(UTC).isoformat(),
        )
        updates["learned_answers"] = answers
        return Candidate.model_validate({**self.model_dump(), **updates})

    @staticmethod
    def _validate_work_auth_prompt(prompt: ProfileFieldPrompt, key: str) -> tuple[CountryCode, bool]:
        cc: CountryCode = "CA" if key.endswith("_ca") else "US"
        if prompt.country_code is not None and prompt.country_code != cc:
            raise ValueError("Work authorization country does not match question key")
        label = prompt.label
        sponsorship = bool(re.search(r"sponsor", label, re.IGNORECASE))
        if not sponsorship and re.search(
            r"\b(?:not|never|no\s+longer|unable|ineligible|unauthorized|prohibited|cannot|can't)\b", label, re.I
        ):
            raise ValueError("Negated authorization requires manual review")
        if re.search(r"\b(?:immigration|work\s+permit|citizenship|citizen|permit\s+status)\b", label, re.I) or (
            re.search(r"\bvisa\b", label, re.I) and not sponsorship
        ) or re.search(r"\bvisa\s+status\b", label, re.I):
            raise ValueError("Immigration status requires manual review")
        if sponsorship and re.search(
            r"\b(?:work\s+authori[sz]ation|authori[sz]ed\s+to\s+work|legally\s+(?:entitled|eligible)|"
            r"eligible\s+to\s+work|right\s+to\s+work)\b", label, re.I,
        ):
            raise ValueError("Combined authorization and sponsorship requires manual review")
        if sponsorship and re.search(r"\b(?:without|no|not|never|do\s+not|don't)\b", label, re.I):
            raise ValueError("Sponsorship polarity requires manual review")
        return cc, sponsorship

    def _single_work_auth_updates(
        self, prompt: ProfileFieldPrompt, key: str, value: bool | None
    ) -> tuple[str, dict[str, Any]]:
        cc, sponsorship = self._validate_work_auth_prompt(prompt, key)
        if value is None:
            raise ValueError("Work authorization answers must be yes or no")
        current = self.work_auth_for(cc)
        answer_key = f"{key}_sponsorship" if sponsorship else key
        if sponsorship and current is None:
            return answer_key, {}
        auth = current or WorkAuthorization(country_code=cc, authorized=value)
        auth_data = auth.model_dump()
        prior = self.learned_answers.get(f"{key}_sponsorship")
        if not sponsorship and prior is not None and isinstance(prior.value, bool):
            auth_data["sponsorship_required"] = prior.value
        auth_data["sponsorship_required" if sponsorship else "authorized"] = value
        replacement = WorkAuthorization.model_validate(auth_data)
        return answer_key, {
            "work_authorizations": [a for a in self.work_authorizations if a.country_code != cc] + [replacement]
        }

    def _single_profile_updates(self, key: str, value: str) -> dict[str, Any]:
        if key in CandidateDemographics.model_fields:
            demographic = CandidateDemographics.model_validate({**self.demographics.model_dump(), key: value})
            return {"demographics": demographic}
        if key == "desired_compensation":
            updated = self.model_copy(update={"desired_compensation": None}).apply_profile_answers({key: value})
            if updated.desired_compensation is None:
                raise ValueError("Invalid compensation answer")
            return {"desired_compensation": updated.desired_compensation}
        if key in {"first_name", "middle_name", "last_name", "phone_number", "email", "work_mode_preference"}:
            return {key: value}
        if key in {"city", "province", "country_code", "postal_code", "street_number", "street_name", "apartment"}:
            location = self.location.model_dump() if self.location else {}
            return {"location": Location.model_validate({**location, key: value})}
        if key in {"linkedin", "linkedin_url", "linkedin_profile", "github", "github_url", "github_profile",
                   "portfolio", "portfolio_url"}:
            return {"social_links": self._single_link_update(key, value)}
        return {}

    def _single_link_update(self, key: str, value: str) -> list[SocialLink]:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Profile links require a valid HTTP(S) URL")
        platform = "LinkedIn" if key.startswith("linkedin") else "GitHub" if key.startswith("github") else "Portfolio"
        purpose = "Portfolio" if platform == "Portfolio" else "Profile"
        link = SocialLink(link=value, website_name=platform, purpose=purpose)
        return [s for s in self.social_links if s.website_name.casefold() != platform.casefold()] + [link]

    def all_skills(self) -> list[Skill]:
        """Return all skills across top-level skills, work experience, and projects."""
        return [
            *self.skills,
            *(s for exp in self.experience for s in exp.skills),
            *(s for proj in self.projects for s in proj.skills),
        ]

    def rollup_skills(self) -> Candidate:
        """Return a copy with experience and project skills merged into top-level `skills` without duplicates."""
        seen: set[str] = set()
        merged: list[Skill] = []
        for skill in self.all_skills():
            key = skill.normalized_name()
            if key and key not in seen:
                seen.add(key)
                merged.append(skill)
        return self.model_copy(update={"skills": merged})

    def _active_and_missing_skills(self) -> tuple[list[Skill], set[str]]:
        skills = self.all_skills()
        active = [s for s in skills if s.status != "Missing"]
        active_keys = {s.normalized_name() for s in active}
        missing_keys = {s.normalized_name() for s in skills if s.status == "Missing"} - active_keys
        return active, missing_keys

    def has_skill(self, target: str) -> bool:
        """Return True if the candidate has a confirmed skill or held certification matching `target`."""
        key = normalize_text(target)
        if not key:
            return False
        active, missing_keys = self._active_and_missing_skills()
        if key in missing_keys:
            return False
        if any(s.matches(target) for s in active):
            return True
        return self.has_certification(target)

    def has_related_skill(self, target: str) -> bool:
        """Return True if `target` is not confirmed, but an active skill is ambiguously related."""
        if self.has_skill(target):
            return False
        active, missing_keys = self._active_and_missing_skills()
        if normalize_text(target) in missing_keys:
            return False
        return any(s.is_related(target) for s in active)

    def has_certification(self, requirement: str) -> bool:
        """Return True if the candidate holds `requirement` (supports 'A or B' alternatives & initialisms)."""
        alternatives = [alt.strip() for alt in _OR_SPLIT_RE.split(requirement) if alt.strip()]
        if not alternatives or not self.certifications:
            return False
        cert_entries = [
            (
                normalize_text(f"{c.name} {c.description}"),
                normalize_text(_CERT_SUFFIX_STRIP_RE.sub("", c.name)),
            )
            for c in self.certifications
        ]
        for alt in alternatives:
            norm_alt = normalize_text(alt)
            core_alt = normalize_text(_CERT_SUFFIX_STRIP_RE.sub("", alt))
            for cert_text, core_cert in cert_entries:
                if (
                    norm_alt == cert_text
                    or _has_whole_phrase(cert_text, norm_alt)
                    or _has_whole_phrase(norm_alt, cert_text)
                ):
                    return True
                if core_alt and core_cert and (
                    core_alt == core_cert
                    or _are_equivalent_skills(core_alt, core_cert)
                    or _is_initialism_pair(core_alt, core_cert)
                    or _is_initialism_pair(core_cert, core_alt)
                ):
                    return True
        return False

    def has_language(self, language: str) -> bool:
        target = normalize_text(language)
        if not target:
            return True
        return any(target in normalize_text(lang) or normalize_text(lang) in target for lang in self.languages)

    def highest_education_rank(self) -> int | None:
        ranks = [EDUCATION_RANK[e.level] for e in self.education if e.level is not None]
        return max(ranks) if ranks else None

    def experience_keys(self) -> list[str]:
        """Return guaranteed-unique keys for every Experience entry (even with repeated employer/title)."""
        counts: dict[str, int] = {}
        keys: list[str] = []
        for idx, exp in enumerate(self.experience, 1):
            base = f"{exp.company} | {exp.title} | {exp.start or idx}"
            counts[base] = counts.get(base, 0) + 1
            keys.append(base if counts[base] == 1 else f"{base} #{counts[base]}")
        return keys

    def estimated_years_experience(self, today: date | None = None) -> float | None:
        """Sum non-overlapping employment intervals in years (never double-counting concurrent roles)."""
        ref_date = today or date.today()
        intervals: list[tuple[int, int]] = []
        for exp in self.experience:
            start_m = _parse_year_month(exp.start, default_month=1, today=ref_date)
            end_m = _parse_year_month(exp.end, default_month=12, today=ref_date)
            if start_m is None or end_m is None or end_m < start_m:
                continue
            intervals.append((start_m, end_m))
        if not intervals:
            return None

        intervals.sort()
        merged: list[list[int]] = [[intervals[0][0], intervals[0][1]]]
        for start_m, end_m in intervals[1:]:
            if start_m <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], end_m)
            else:
                merged.append([start_m, end_m])

        total_months = sum((end_m - start_m + 1) for start_m, end_m in merged)
        return round(total_months / 12.0, 2)

    def outcome_facts(self) -> list[tuple[str, Outcome]]:
        """Return all verified Outcome records paired with their owning role/project key."""
        facts: list[tuple[str, Outcome]] = []
        for key, exp in zip(self.experience_keys(), self.experience, strict=True):
            for outcome in exp.outcomes:
                facts.append((key, outcome))
        for proj in self.projects:
            for outcome in proj.outcomes:
                facts.append((proj.name, outcome))
        return facts

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def contact_lines(self) -> list[str]:
        """Formatted contact items for résumé/letter headers."""
        items: list[str] = []
        if self.location:
            loc = ", ".join(p for p in (self.location.city, self.location.province) if p)
            if loc:
                items.append(loc)
        for value in (self.email, self.phone_number):
            if value and value.strip():
                items.append(value.strip())
        for social in self.social_links:
            if social.link and social.link.strip() not in items:
                items.append(social.link.strip())
        return items

    def factual_numbers(self) -> set[str]:
        """Numbers in résumé career facts, excluding learned answers and profile metadata."""
        facts = self.model_dump_json(include={"experience", "projects", "education", "certifications", "skills"})
        return {m.replace(",", "") for m in NUMBER_RE.findall(facts)}

    def search_defaults(self) -> dict[str, str | None]:
        """Default search role (latest Experience.title), seniority, and location from Candidate."""
        latest_title: str | None = None
        if self.experience:
            current = next(
                (e for e in self.experience if any(t in e.end.casefold() for t in ("present", "current", "now"))),
                self.experience[0],
            )
            latest_title = current.title
        return {
            "latest_title": latest_title,
            "seniority": self.seniority,
            "city": self.location.city if self.location else None,
            "province": self.location.province if self.location else None,
            "country_code": self.location.country_code if self.location else None,
        }

    def work_auth_for(self, country_code: CountryCode) -> WorkAuthorization | None:
        """Return stored WorkAuthorization for `country_code`, or None if unset."""
        target = country_code.upper()
        for auth in self.work_authorizations:
            if auth.country_code.upper() == target:
                return auth
        return None

    def sponsorship_for(self, country_code: CountryCode) -> bool | None:
        """Return the confirmed sponsorship answer, including one recorded before authorization."""
        auth = self.work_auth_for(country_code)
        if auth is not None and auth.sponsorship_required is not None:
            return auth.sponsorship_required
        answer = self.learned_answers.get(f"work_authorization_{country_code.casefold()}_sponsorship")
        return answer.value if answer is not None and isinstance(answer.value, bool) else None


    def apply_profile_answers(self, answers: Mapping[str, Any]) -> Candidate:
        """Apply user-supplied profile answers keyed by ProfileFieldKey, ignoring empty or 'skip' values."""
        from domain.job import Compensation

        auth_by_cc: dict[CountryCode, WorkAuthorization] = {a.country_code: a for a in self.work_authorizations}
        demo_updates: dict[str, str] = {}
        desired_comp = self.desired_compensation

        demo_keys = {
            "gender",
            "race_ethnicity",
            "veteran_status",
            "disability_status",
            "visual_minority",
            "indigenous_status",
        }

        for raw_key, raw_val in answers.items():
            if raw_val is None:
                continue
            if isinstance(raw_val, str):
                cleaned = raw_val.strip()
                if not cleaned or cleaned.casefold() == "skip":
                    continue
            else:
                cleaned = ""

            if raw_key in {"work_authorization_ca", "work_authorization_us"}:
                cc: CountryCode = "CA" if raw_key == "work_authorization_ca" else "US"
                if isinstance(raw_val, WorkAuthorization):
                    auth_by_cc[cc] = raw_val.model_copy(update={"country_code": cc})
                elif isinstance(raw_val, Mapping):
                    auth_by_cc[cc] = WorkAuthorization.model_validate({**dict(raw_val), "country_code": cc})
                elif isinstance(raw_val, bool):
                    prior = auth_by_cc.get(cc)
                    auth_by_cc[cc] = WorkAuthorization(
                        country_code=cc, authorized=raw_val,
                        sponsorship_required=prior.sponsorship_required if prior else None,
                    )
                elif isinstance(raw_val, str):
                    low = cleaned.casefold()
                    if low in {"no", "false", "not authorized", "unauthorized"}:
                        prior = auth_by_cc.get(cc)
                        auth_by_cc[cc] = WorkAuthorization(
                            country_code=cc, authorized=False,
                            sponsorship_required=prior.sponsorship_required if prior else None,
                        )
                    elif "sponsor" in low:
                        needs_sponsor = not any(
                            neg in low for neg in ("no sponsor", "not require", "don't require", "without sponsor")
                        )
                        authorized = not low.startswith("no")
                        auth_by_cc[cc] = WorkAuthorization(
                            country_code=cc,
                            authorized=authorized,
                            sponsorship_required=needs_sponsor,
                            permit_label=None if low in {"yes", "no"} else cleaned,
                        )
                    else:
                        permit = None if low in {"yes", "true", "authorized"} else cleaned
                        prior = auth_by_cc.get(cc)
                        auth_by_cc[cc] = WorkAuthorization(
                            country_code=cc,
                            authorized=True,
                            sponsorship_required=prior.sponsorship_required if prior else None,
                            permit_label=permit,
                        )
            elif raw_key in demo_keys:
                demo_updates[raw_key] = cleaned if isinstance(raw_val, str) else str(raw_val).strip()
            elif raw_key == "desired_compensation":
                if isinstance(raw_val, Compensation):
                    desired_comp = raw_val
                elif isinstance(raw_val, Mapping):
                    desired_comp = Compensation.model_validate(dict(raw_val))
                elif isinstance(raw_val, (int, float)):
                    num = float(raw_val)
                    desired_comp = Compensation(
                        minimum=num,
                        maximum=num,
                        interval="yearly" if num >= 1000 else "hourly",
                    )
                elif isinstance(raw_val, str):
                    parsed = extract_compensation_spread(cleaned)
                    if parsed is not None:
                        desired_comp = parsed
                    else:
                        digits = re.sub(r"[^0-9.]", "", cleaned)
                        if digits:
                            num = float(digits)
                            if "k" in cleaned.casefold() and num < 1000:
                                num *= 1000.0
                            desired_comp = Compensation(
                                minimum=num,
                                maximum=num,
                                interval="hourly" if "hr" in cleaned.casefold() or num < 500 else "yearly",
                            )

        merged_demo = self.demographics.model_copy(update=demo_updates) if demo_updates else self.demographics
        return self.model_copy(
            update={
                "work_authorizations": list(auth_by_cc.values()),
                "demographics": merged_demo,
                "desired_compensation": desired_comp,
            }
        )


    @classmethod
    def from_parsed_resume(cls, *, parsed: ParsedResume) -> Candidate:
        """Deterministically build a Candidate from a `ParsedResume`, leaving unknowns unset."""
        text = parsed.text or ""
        links = tuple(getattr(parsed, "links", ()) or ())
        header_lines, sections = _split_resume_sections(text)

        first_name, middle_name, last_name = _extract_name(header_lines)
        email = _extract_email(text)
        phone_number = _extract_phone(header_lines, text)
        location = _extract_location(header_lines, text)
        social_links = _extract_social_links(links, text)

        experience = _parse_experience_section(sections.get("experience", []))
        projects = _parse_projects_section(sections.get("projects", []))
        education = _parse_education_section(sections.get("education", []))
        skills = _parse_skills_section(sections.get("skills", []))
        certifications = _parse_certifications_section(sections.get("certifications", []))
        languages = _parse_languages_section(sections.get("languages", []))
        interests = _parse_comma_list_section(sections.get("interests", []))

        work_authorizations = _extract_work_authorizations(text)
        work_mode_preference = _extract_remote_preference(header_lines, text)
        desired_compensation = _extract_desired_compensation(text)

        base = cls(
            first_name=first_name,
            middle_name=middle_name,
            last_name=last_name,
            location=location,
            phone_number=phone_number,
            email=email,
            social_links=social_links,
            experience=experience,
            projects=projects,
            education=education,
            skills=skills,
            certifications=certifications,
            languages=languages,
            interests=interests,
            work_authorizations=work_authorizations,
            desired_compensation=desired_compensation,
            work_mode_preference=work_mode_preference,
        ).rollup_skills()

        seniority = _infer_seniority(base.experience, base.estimated_years_experience())
        if seniority is not None:
            base = base.model_copy(update={"seniority": seniority})
        return base


# --- Deterministic Résumé Parsing Helpers ------------------------------------

_CA_PROVINCE_CODES: frozenset[str] = frozenset(get_args(CanadianProvince))
_US_STATE_CODES: frozenset[str] = frozenset(get_args(USState))

_SECTION_ALIASES: dict[str, str] = {
    "experience": "experience",
    "work experience": "experience",
    "professional experience": "experience",
    "employment": "experience",
    "employment history": "experience",
    "career history": "experience",
    "work history": "experience",
    "projects": "projects",
    "selected projects": "projects",
    "key projects": "projects",
    "notable projects": "projects",
    "personal projects": "projects",
    "education": "education",
    "academic background": "education",
    "academics": "education",
    "education & training": "education",
    "skills": "skills",
    "technical skills": "skills",
    "core competencies": "skills",
    "competencies": "skills",
    "technologies": "skills",
    "tools": "skills",
    "skills & tools": "skills",
    "certifications": "certifications",
    "licenses": "certifications",
    "certifications & licenses": "certifications",
    "licenses & certifications": "certifications",
    "credentials": "certifications",
    "training": "certifications",
    "languages": "languages",
    "spoken languages": "languages",
    "interests": "interests",
    "hobbies": "interests",
    "summary": "summary",
    "profile": "summary",
    "professional summary": "summary",
    "objective": "summary",
    "about": "summary",
}

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}")
_HTTP_URL_RE = re.compile(r"https?://[^\s<>'\"\)\]]+", re.IGNORECASE)
_LOCATION_LINE_RE = re.compile(
    r"(?:^|[:|•·]\s*)([A-Za-z][A-Za-z .'-]{1,40}),\s*([A-Z]{2})(?:\s*,?\s*(?:Canada|CA|USA|US|United States))?\b"
)
_POSTAL_CA_RE = re.compile(r"\b([A-Z]\d[A-Z]\s?\d[A-Z]\d)\b", re.IGNORECASE)
_ZIP_US_RE = re.compile(r"\b(\d{5}(?:-\d{4})?)\b")
PARSER_VERSION = 2

_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-•*–—]|(?:\d+[.)]))\s+")
_BULLET_GLYPH_ONLY_RE = re.compile(r"^\s*[•▪◦‣∙]\s*$")
_BARE_PROFILE_RE = re.compile(
    r"\b(?:www\.)?(?:linkedin\.com/in/[\w%.-]+|github\.com/[\w.-]+(?:/[\w.-]+)?|gitlab\.com/[\w.-]+(?:/[\w.-]+)?)",
    re.IGNORECASE,
)
_SKILL_LABEL_RE = re.compile(r"^[A-Z][A-Za-z0-9 &/+.-]{0,30}:\s")
_SCHOOL_RE = re.compile(
    r"\b(?:college|university|institute|school|academy|polytechnic|c[ée]gep)\b", re.IGNORECASE
)
_LOCATION_PART_RE = re.compile(r"^[A-Za-z][A-Za-z .'-]{1,40},\s*[A-Z]{2}$")
_DATE_TOKEN_PAT = (
    r"(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+(?:19|20)\d{2}"
    r"|(?:19|20)\d{2}-\d{1,2}"
    r"|(?:19|20)\d{2})"
)
_DATE_RANGE_RE = re.compile(
    rf"({_DATE_TOKEN_PAT})\s*(?:[-–—]+|\bto\b)\s*({_DATE_TOKEN_PAT}|Present|Current|Now)",
    re.IGNORECASE,
)
_OUTCOME_METRIC_RE = re.compile(
    r"(\$?\d{1,3}(?:,\d{3})*(?:\.\d+)?|\$?\d+(?:\.\d+)?)\s*"
    r"(%|percent|x|k|m|ms|s|sec|seconds|min|minutes|hrs?|hours|days?|months?|users?|clients?|patients?|students?|employees?)?",
    re.IGNORECASE,
)
_OUTCOME_RISE_RE = re.compile(r"\b(?:increas\w*|improv\w*|boost\w*|grew|grow\w*|rais\w*|higher|faster|gain\w*)\b", re.I)
_OUTCOME_DECREASE_RE = re.compile(r"\b(?:reduc\w*|decreas\w*|cut\w*|lower\w*|slash\w*|sav\w*|drop\w*|fewer)\b", re.I)
_EDU_LEVEL_PATTERNS: tuple[tuple[EducationLevel, re.Pattern[str]], ...] = (
    ("Doctorate", re.compile(r"\b(?:ph\.?d\.?|doctorate|doctoral)\b", re.I)),
    ("Master", re.compile(r"\b(?:master(?:'s)?|m\.?sc\.?|m\.?a\.?|m\.?eng\.?|mba)\b", re.I)),
    ("Bachelor", re.compile(r"\b(?:bachelor(?:'s)?|b\.?sc\.?|b\.?a\.?|b\.?eng\.?|b\.?s\.?)\b", re.I)),
    ("Associate", re.compile(r"\b(?:associate(?:'s)?|a\.?s\.?|a\.?a\.?)\b", re.I)),
    ("Diploma", re.compile(r"\bdiploma\b", re.I)),
    ("Certificate", re.compile(r"\bcertificate\b", re.I)),
    ("High School", re.compile(r"\b(?:high school|secondary school|ged)\b", re.I)),
)


def _split_resume_sections(text: str) -> tuple[list[str], dict[str, list[str]]]:
    header_lines: list[str] = []
    sections: dict[str, list[str]] = {}
    current_section: str | None = None

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        canon_probe = re.sub(r"[:\-–—_]+$", "", stripped).strip().casefold()
        if stripped and len(stripped) <= 48 and canon_probe in _SECTION_ALIASES:
            current_section = _SECTION_ALIASES[canon_probe]
            sections.setdefault(current_section, [])
            continue
        if current_section is None:
            if stripped:
                header_lines.append(stripped)
        else:
            sections[current_section].append(raw_line.rstrip())
    return header_lines, sections


def _extract_name(header_lines: list[str]) -> tuple[str, str | None, str]:
    for line in header_lines:
        if _EMAIL_RE.search(line) or _PHONE_RE.search(line) or _HTTP_URL_RE.search(line):
            continue
        if _LOCATION_LINE_RE.search(line) or ":" in line:
            continue
        tokens = [t for t in re.split(r"\s+", line.strip()) if t]
        if 1 <= len(tokens) <= 4 and all(re.fullmatch(r"[A-Za-z][A-Za-z'.-]*", t) for t in tokens):
            if len(tokens) == 1:
                return tokens[0], None, ""
            if len(tokens) == 2:
                return tokens[0], None, tokens[1]
            return tokens[0], " ".join(tokens[1:-1]), tokens[-1]
    return "Candidate", None, ""


def _extract_email(text: str) -> str | None:
    match = _EMAIL_RE.search(text)
    return match.group(0) if match else None


def _extract_phone(header_lines: list[str], text: str) -> str | None:
    probe = "\n".join(header_lines) if header_lines else text[:600]
    match = _PHONE_RE.search(probe)
    return match.group(0).strip() if match else None


def _extract_location(header_lines: list[str], full_text: str) -> Location | None:
    loc_lines = [ln.strip() for ln in full_text.splitlines() if ln.strip().casefold().startswith("location:")]
    probe_lines = [*header_lines, *loc_lines]
    for line in probe_lines:
        clean_line = re.sub(r"^location:\s*", "", line, flags=re.IGNORECASE)
        match = _LOCATION_LINE_RE.search(clean_line)
        if not match:
            continue
        city = match.group(1).strip()
        region = match.group(2).upper()
        country: CountryCode | None = None
        province: CanadianProvince | USState | None = None
        if region in _CA_PROVINCE_CODES:
            province = region  # type: ignore[assignment]
            country = "CA"
        elif region in _US_STATE_CODES:
            province = region  # type: ignore[assignment]
            country = "US"
        if province is None:
            continue
        postal: str | None = None
        if country == "CA":
            m_post = _POSTAL_CA_RE.search(clean_line)
            postal = m_post.group(1).upper() if m_post else None
        elif country == "US":
            m_zip = _ZIP_US_RE.search(clean_line)
            postal = m_zip.group(1) if m_zip else None
        return Location(city=city, province=province, country_code=country, postal_code=postal)
    return None


def _extract_social_links(links: Sequence[str], text: str) -> list[SocialLink]:
    seen: set[str] = set()
    result: list[SocialLink] = []
    for raw in [*links, *_HTTP_URL_RE.findall(text), *_BARE_PROFILE_RE.findall(text)]:
        url = raw.strip().rstrip(".,;)")
        if not url:
            continue
        if not url.casefold().startswith(("http://", "https://")):
            url = f"https://{url}"
        if url.casefold() in seen:
            continue
        seen.add(url.casefold())
        host = (urlsplit(url).hostname or "").casefold()
        if "linkedin.com" in host:
            result.append(SocialLink(link=url, website_name="LinkedIn", purpose="Profile"))
        elif "github.com" in host:
            result.append(SocialLink(link=url, website_name="GitHub", purpose="Portfolio"))
        elif "gitlab.com" in host:
            result.append(SocialLink(link=url, website_name="GitLab", purpose="Portfolio"))
        else:
            name = host.removeprefix("www.") or "Website"
            result.append(SocialLink(link=url, website_name=name, purpose="Portfolio"))

    # Collapse a deep link (e.g. a repo URL) into its shorter profile URL for the same host.
    best: dict[tuple[str, str], SocialLink] = {}
    order: list[tuple[str, str]] = []
    for social in result:
        parsed = urlsplit(social.link)
        segments = [part for part in parsed.path.split("/") if part]
        key = ((parsed.hostname or "").casefold().removeprefix("www."), segments[0].casefold() if segments else "")
        current = best.get(key)
        if current is None:
            best[key] = social
            order.append(key)
        elif len(segments) < len([part for part in urlsplit(current.link).path.split("/") if part]):
            best[key] = social
    return [best[key] for key in order]


def _extract_outcomes_from_bullets(bullets: Sequence[str], default_skill: str) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for bullet in bullets:
        for match in _OUTCOME_METRIC_RE.finditer(bullet):
            raw_num, raw_unit = match.group(1), match.group(2)
            has_dollar = raw_num.startswith("$")
            clean_num = raw_num.lstrip("$").replace(",", "")
            try:
                num_val: int | float = float(clean_num) if "." in clean_num else int(clean_num)
            except ValueError:
                continue
            unit = "$" if has_dollar and not raw_unit else (raw_unit.lower() if raw_unit else None)
            if unit is None and not has_dollar:
                # Skip bare years or un-united numbers (e.g. 2023)
                if 1900 <= float(num_val) <= 2100:
                    continue
                continue
            if _OUTCOME_DECREASE_RE.search(bullet) and not _OUTCOME_RISE_RE.search(bullet):
                change_type: Literal["rise", "decrease", "achieved"] = "decrease"
            elif _OUTCOME_RISE_RE.search(bullet):
                change_type = "rise"
            else:
                change_type = "achieved"
            outcomes.append(
                Outcome(
                    numeric=num_val,
                    change_type=change_type,
                    skill=default_skill or "Delivery",
                    evaluation_type=unit,
                    process=bullet[:160],
                )
            )
            break
    return outcomes


def _detect_employment_type(text: str) -> EmploymentType | None:
    low = text.casefold()
    if "co-op" in low or "coop" in low:
        return "Co-op"
    if "intern" in low:
        return "Internship"
    if "contract" in low:
        return "Contract"
    if "part-time" in low or "part time" in low:
        return "Part-time"
    if "full-time" in low or "full time" in low:
        return "Full-time"
    return None


def _split_top_level(text: str, separators: str = ",;|•") -> list[str]:
    """Split on separators outside parentheses so stacked tool lists stay intact."""
    parts: list[str] = []
    buffer: list[str] = []
    depth = 0
    for char in text:
        if char in "([":
            depth += 1
        elif char in ")]":
            depth = max(0, depth - 1)
        if depth == 0 and char in separators:
            part = "".join(buffer).strip()
            if part:
                parts.append(part)
            buffer = []
        else:
            buffer.append(char)
    part = "".join(buffer).strip()
    if part:
        parts.append(part)
    return parts


def _unpack_skill_token(token: str) -> list[str]:
    """Return a skill plus its parenthesized sub-skills, dropping prose notes and project names."""
    cleaned = " ".join(token.split()).strip(" ,;•").rstrip(".")
    if not cleaned:
        return []
    match = re.match(r"^(?P<base>[^()]+?)\s*\((?P<inner>[^()]*)\)\s*$", cleaned)
    if match is None:
        return [cleaned]
    base = match.group("base").strip(" -–—,;:")
    names = [base] if base else []
    for inner in _split_top_level(match.group("inner"), ",;"):
        inner = inner.strip(" .")
        if not inner or len(inner) < 4:
            continue
        if re.match(r"(?i)^(?:currently|learning|using|e\.g\.)\b", inner):
            continue
        if " " not in inner and not inner.isupper():
            continue
        names.append(inner)
    return names


def _split_role_header(header: str) -> tuple[str, str, str] | None:
    """Return `(title, company, location)` for a one-line role header, or None when unparseable."""
    clean = _DATE_RANGE_RE.sub("", header).strip(" |–—-,()")
    parts = [part.strip() for part in re.split(r"\s*[|·—–]\s*|\s+at\s+|\s+@\s+", clean) if part.strip()]
    if len(parts) < 2:
        parts = [part.strip() for part in clean.split(",") if part.strip()]
    if len(parts) < 2:
        return None
    location = ", ".join(parts[2:]) if len(parts) >= 3 else ""
    return parts[0], parts[1], location


def _parse_experience_section(lines: list[str]) -> list[Experience]:
    entries: list[Experience] = []
    header: str | None = None
    dates: tuple[str, str] = ("", "")
    bullets: list[str] = []
    pending: list[str] = []
    skills: list[Skill] = []

    def close_bullet() -> None:
        nonlocal pending
        if pending:
            bullets.append(" ".join(pending).strip())
            pending = []

    def add_fragment(text: str) -> None:
        nonlocal pending
        fragment = " ".join(text.split())
        if not fragment:
            return
        if pending and pending[-1].rstrip().endswith((".", "!", "?")):
            close_bullet()
        pending.append(fragment)

    def flush() -> None:
        nonlocal header, dates, bullets, pending, skills
        close_bullet()
        parsed = _split_role_header(header) if header else None
        if parsed is not None:
            title, company, location = parsed
            entries.append(
                Experience(
                    company=company,
                    title=title,
                    employment_type=_detect_employment_type(header or ""),
                    start=dates[0],
                    end=dates[1],
                    location=location,
                    skills=list(skills),
                    outcomes=_extract_outcomes_from_bullets(bullets, title),
                    key_takeaways=list(bullets),
                )
            )
        header = None
        dates = ("", "")
        bullets = []
        pending = []
        skills = []

    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        if _BULLET_GLYPH_ONLY_RE.match(stripped):
            close_bullet()
            continue
        if _BULLET_PREFIX_RE.match(raw):
            bullet = _BULLET_PREFIX_RE.sub("", stripped).strip().strip("•").strip()
            if bullet:
                add_fragment(bullet)
            continue
        if stripped.casefold().startswith("skills:"):
            close_bullet()
            for item in _split_top_level(stripped.split(":", 1)[1]):
                for name in _unpack_skill_token(item):
                    skills.append(Skill(name=name, status="Confirmed"))
            continue
        date_match = _DATE_RANGE_RE.search(stripped)
        if date_match is not None:
            if header is not None and not bullets and not pending and not dates[0]:
                dates = (date_match.group(1).strip(), date_match.group(2).strip())
                continue
            flush()
            header = _DATE_RANGE_RE.sub("", stripped).strip(" |–—-,()")
            dates = (date_match.group(1).strip(), date_match.group(2).strip())
            continue
        if header is None:
            header = stripped
            continue
        add_fragment(stripped)
    flush()
    return entries


_PROJECT_HEADER_RE = re.compile(r"\s[—–|]\s|\s·\s")
_TECH_HINT_RE = re.compile(
    r"\b(?:python|sql|c#|c\+\+|\.net|pandas|typescript|javascript|react|azure|docker|java|go|rust)\b",
    re.IGNORECASE,
)


def _parse_projects_section(lines: list[str]) -> list[Project]:
    projects: list[Project] = []
    name: str | None = None
    link: str | None = None
    skills: list[Skill] = []
    bullets: list[str] = []
    pending: list[str] = []

    def close_bullet() -> None:
        nonlocal pending
        if pending:
            bullets.append(" ".join(pending).strip())
            pending = []

    def add_fragment(text: str) -> None:
        nonlocal pending
        fragment = " ".join(text.split())
        if not fragment:
            return
        if pending and pending[-1].rstrip().endswith((".", "!", "?")):
            close_bullet()
        pending.append(fragment)

    def flush() -> None:
        nonlocal name, link, skills, bullets, pending
        close_bullet()
        if name:
            projects.append(
                Project(
                    name=name,
                    link=link,
                    skills=list(skills),
                    outcomes=_extract_outcomes_from_bullets(bullets, name),
                    key_takeaways=list(bullets),
                )
            )
        name = None
        link = None
        skills = []
        bullets = []
        pending = []

    def start_project(line: str) -> None:
        nonlocal name, link
        url_match = _HTTP_URL_RE.search(line) or _BARE_PROFILE_RE.search(line)
        if url_match is not None:
            url = url_match.group(0).rstrip(".,;)")
            link = url if url.casefold().startswith(("http://", "https://")) else f"https://{url}"
        without_url = _HTTP_URL_RE.sub("", _BARE_PROFILE_RE.sub("", line)).strip(" |–—-,()")
        parts = [part.strip() for part in re.split(r"\s*[|—–]\s*|\s+·\s+", without_url) if part.strip()]
        name = parts[0] if parts else without_url
        stack = ""
        if len(parts) >= 3:
            stack = parts[-1]
        elif len(parts) == 2 and ("," in parts[1] or _TECH_HINT_RE.search(parts[1])):
            stack = parts[1]
        if stack:
            for item in _split_top_level(stack):
                for skill_name in _unpack_skill_token(item):
                    skills.append(Skill(name=skill_name, status="Confirmed"))

    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        if _BULLET_GLYPH_ONLY_RE.match(stripped):
            close_bullet()
            continue
        if _BULLET_PREFIX_RE.match(raw):
            bullet = _BULLET_PREFIX_RE.sub("", stripped).strip().strip("•").strip()
            if bullet:
                add_fragment(bullet)
            continue
        if re.match(r"(?i)^(?:repository|repo|link|project link|github|gitlab)\s*:", stripped):
            close_bullet()
            url_match = _HTTP_URL_RE.search(stripped) or _BARE_PROFILE_RE.search(stripped)
            if url_match is not None:
                url = url_match.group(0).rstrip(".,;)")
                link = url if url.casefold().startswith(("http://", "https://")) else f"https://{url}"
            continue
        if _HTTP_URL_RE.fullmatch(stripped) or _BARE_PROFILE_RE.fullmatch(stripped):
            close_bullet()
            url = stripped.rstrip(".,;)")
            link = url if url.casefold().startswith(("http://", "https://")) else f"https://{url}"
            continue
        if _PROJECT_HEADER_RE.search(stripped) or name is None:
            flush()
            start_project(stripped)
            continue
        add_fragment(stripped)
    flush()
    return projects


def _parse_education_section(lines: list[str]) -> list[Education]:
    entries: list[Education] = []
    for raw in lines:
        stripped = _BULLET_PREFIX_RE.sub("", raw.strip()).strip()
        if not stripped:
            continue
        start, end = "", ""
        date_match = _DATE_RANGE_RE.search(stripped)
        if date_match is not None:
            start, end = date_match.group(1).strip(), date_match.group(2).strip()
            stripped = _DATE_RANGE_RE.sub("", stripped).strip(" |–—-(),")
        else:
            year_match = re.search(r"\b((?:19|20)\d{2})\b", stripped)
            if year_match is not None:
                end = year_match.group(1)
                stripped = stripped.replace(year_match.group(0), "").strip(" |–—-(),")

        parts: list[str] = []
        for chunk in re.split(r"\s*[|·—–]\s*", stripped):
            chunk = chunk.strip(" ,;")
            if not chunk or _LOCATION_PART_RE.match(chunk):
                continue
            parts.extend(part for part in _split_top_level(chunk, ",") if part)
        if not parts:
            continue

        school = next((part for part in parts if _SCHOOL_RE.search(part)), None)
        degree_part = next(
            (part for part in parts if any(pattern.search(part) for _, pattern in _EDU_LEVEL_PATTERNS)), None
        )
        if school is None:
            school = parts[-1] if len(parts) >= 2 else parts[0]
        if degree_part is None or degree_part == school:
            degree_part = next((part for part in parts if part != school), "")
        field_part = next((part for part in parts if part not in {school, degree_part}), "")
        degree, field_of_study = "", field_part
        if degree_part:
            split_degree = re.split(r"\s+in\s+", degree_part, maxsplit=1, flags=re.IGNORECASE)
            degree = split_degree[0].strip()
            if len(split_degree) == 2:
                field_of_study = split_degree[1].strip()

        level: EducationLevel | None = None
        level_probe = degree_part or stripped
        for candidate_level, pattern in _EDU_LEVEL_PATTERNS:
            if pattern.search(level_probe):
                level = candidate_level
                break
        if level is None and any(tok in level_probe.casefold() for tok in ("in progress", "expected", "current")):
            level = "Current"

        entries.append(
            Education(
                school=school,
                level=level,
                degree=degree,
                field_of_study=field_of_study,
                start=start,
                end=end,
            )
        )
    return entries


def _parse_comma_list_section(lines: list[str]) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    for raw in lines:
        stripped = _BULLET_PREFIX_RE.sub("", raw.strip()).strip()
        if not stripped:
            continue
        if ":" in stripped:
            stripped = stripped.split(":", 1)[1]
        for token in re.split(r"[,;|•]+", stripped):
            cleaned = " ".join(token.strip().split())
            if cleaned and cleaned.casefold() not in seen:
                seen.add(cleaned.casefold())
                items.append(cleaned)
    return items


def _parse_skills_section(lines: list[str]) -> list[Skill]:
    groups: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        if not groups or _SKILL_LABEL_RE.match(stripped):
            groups.append(stripped)
        else:
            groups[-1] = f"{groups[-1]} {stripped}"

    skills: list[Skill] = []
    seen: set[str] = set()
    for group in groups:
        label, _, body = group.partition(":")
        body = body if body and len(label) <= 32 else group
        for token in _split_top_level(body):
            for name in _unpack_skill_token(token):
                key = name.casefold()
                if key not in seen:
                    seen.add(key)
                    skills.append(Skill(name=name, status="Confirmed"))
    return skills


def _parse_certifications_section(lines: list[str]) -> list[Certification]:
    certs: list[Certification] = []
    for raw in lines:
        stripped = _BULLET_PREFIX_RE.sub("", raw.strip()).strip()
        if not stripped:
            continue
        date_achieved = ""
        yr_m = re.search(rf"\b({_DATE_TOKEN_PAT})\b", stripped, re.I)
        if yr_m:
            date_achieved = yr_m.group(1).strip()
            stripped = stripped.replace(yr_m.group(0), "").strip(" |–—-(),")
        parts = [p.strip() for p in re.split(r"\s*[|—–]\s*", stripped, maxsplit=1) if p.strip()]
        name = parts[0] if parts else stripped
        desc = parts[1] if len(parts) == 2 else ""
        if name:
            certs.append(Certification(name=name, date_achieved=date_achieved, description=desc))
    return certs


def _parse_languages_section(lines: list[str]) -> list[str]:
    langs: list[str] = []
    for item in _parse_comma_list_section(lines):
        cleaned = re.sub(r"\s*\([^)]*\)", "", item).strip()
        if cleaned:
            langs.append(cleaned)
    return langs


def _infer_seniority(experience: Sequence[Experience], years: float | None) -> Seniority | None:
    if not experience and years is None:
        return None
    if experience:
        latest_title = experience[0].title.casefold()
        if any(w in latest_title for w in ("lead", "principal", "director", "architect", "vp", "chief")):
            return "Lead"
        if any(w in latest_title for w in ("senior", "sr.", "sr ", "staff")):
            return "Senior"
        if any(w in latest_title for w in ("intern", "co-op", "coop")):
            if years is None or years < 1.5:
                return "Intern"
        if any(w in latest_title for w in ("junior", "jr.", "jr ")):
            return "Junior"
    if years is None:
        return None
    if years < 1.0:
        return "Entry"
    if years < 2.5:
        return "Junior"
    if years < 5.5:
        return "Mid"
    if years < 9.0:
        return "Senior"
    return "Lead"


def _extract_work_authorizations(text: str) -> list[WorkAuthorization]:
    auths: list[WorkAuthorization] = []
    low = text.casefold()
    negative = re.search(r"\b(?:no|not|without|don't|do not)\s+(?:require\s+)?(?:visa\s+)?sponsorship\b", low)
    positive = re.search(r"\b(?:requires?|need(?:s)?)\s+(?:visa\s+)?sponsorship\b", low)
    needs_sponsor = False if negative else True if positive else None
    if re.search(r"\b(?:canadian citizen|permanent resident of canada|authorized to work in canada)\b", low):
        auths.append(WorkAuthorization(country_code="CA", authorized=True, sponsorship_required=needs_sponsor))
    if re.search(r"\b(?:u\.?s\.?\s+citizen|green card|authorized to work in the (?:u\.?s\.?|united states))\b", low):
        auths.append(WorkAuthorization(country_code="US", authorized=True, sponsorship_required=needs_sponsor))
    return auths


def _extract_remote_preference(header_lines: list[str], text: str) -> WorkMode | None:
    probe_lines = [
        *header_lines,
        *[ln for ln in text.splitlines() if re.search(r"\b(?:work\s*mode|preference|availability)\b", ln, re.I)],
    ]
    probe = "\n".join(probe_lines).casefold()
    if re.search(r"\b(?:open to remote|remote[- ]only|remote preferred|remote)\b", probe):
        return "Remote"
    if re.search(r"\bhybrid\b", probe):
        return "Hybrid"
    if re.search(r"\b(?:onsite|on-site)\b", probe):
        return "Onsite"
    return None


def _extract_desired_compensation(text: str) -> Compensation | None:
    for line in text.splitlines():
        if re.search(r"\b(?:salary|compensation|expected pay|target pay|desired pay|hourly rate)\b", line, re.I):
            comp = extract_compensation_spread(line)
            if comp is not None:
                return comp
    return None


class StoredCandidateProfile(BaseModel):
    """Candidate aggregate associated with a particular résumé."""

    profile_id: str = Field(min_length=1)
    resume_path: str
    resume_sha256: str = Field(min_length=64, max_length=64)
    parser_version: int = Field(
        default=0, ge=0, description="Deterministic parser revision that produced `candidate`."
    )
    candidate: Candidate
    updated_at: str

    @field_validator("profile_id")
    @classmethod
    def strip_profile_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("profile_id must not be blank")
        return value


from domain.job import Compensation  # noqa: E402

Candidate.model_rebuild()

__all__ = [
    "CanadianProvince",
    "Candidate",
    "CandidateDemographics",
    "CandidateInterestInference",
    "Certification",
    "CountryCode",
    "EDUCATION_RANK",
    "Education",
    "EducationLevel",
    "EmploymentType",
    "Experience",
    "Location",
    "LearnedFieldAnswer",
    "Outcome",
    "PARSER_VERSION",
    "ParsedResume",
    "ProfileFieldKey",
    "Project",
    "Seniority",
    "Skill",
    "SocialLink",
    "StoredCandidateProfile",
    "USState",
    "WorkAuthorization",
    "WorkMode",
]
