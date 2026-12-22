"""Strict job search domain contracts."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from urllib.parse import SplitResult, urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

_URL_FORBIDDEN = re.compile(r"[\x00-\x20\x7f-\x9f\s\\]")
_ASCII_DNS_HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+"
)


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("blank_label")
    return value


Label = Annotated[str, AfterValidator(_not_blank)]


class JobSourceKey(DomainModel):
    provider: Literal["indeed", "linkedin", "greenhouse"]
    provider_job_id: str = Field(min_length=1)

    @field_validator("provider_job_id")
    @classmethod
    def id_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("blank_provider_id")
        return value


class JobAlias(DomainModel):
    source: JobSourceKey
    url: str

    @model_validator(mode="after")
    def validate_url(self) -> Self:
        if _URL_FORBIDDEN.search(self.url) or "#" in self.url:
            raise ValueError("invalid_board_url")
        try:
            url = urlsplit(self.url)
            port = url.port
        except ValueError:
            raise ValueError("invalid_board_url") from None
        if self.source.provider == "greenhouse":
            valid = _is_greenhouse_posting(self.url, self.source.provider_job_id)
        else:
            valid = _is_provider_page(url, port, f"{self.source.provider}.com")
        if not valid:
            raise ValueError("invalid_board_url")
        return self


def _is_greenhouse_posting(url: str, provider_job_id: str) -> bool:
    """Only Greenhouse's own pages for the selected board, not arbitrary employer URLs or redirects."""
    match = re.fullmatch(
        r"https://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9_-]+)/jobs/([0-9]+)", url
    ) or re.fullmatch(r"https://job-boards\.greenhouse\.io/embed/job_app\?for=([A-Za-z0-9_-]+)&token=([0-9]+)", url)
    return match is not None and provider_job_id == f"{match[1]}:{match[2]}"


def _is_provider_page(url: SplitResult, port: int | None, domain: str) -> bool:
    """A plain https page on the provider's own domain: no credentials, port or look-alike host."""
    host = url.hostname
    return not (
        url.scheme != "https"
        or not host
        or not url.netloc.isascii()
        or url.netloc.lower() != host
        or len(host) > 253
        or _ASCII_DNS_HOST.fullmatch(host) is None
        or not (host == domain or host.endswith("." + domain))
        or url.username is not None
        or url.password is not None
        or "@" in url.netloc
        or port is not None
        or ":" in url.netloc
        or url.fragment
    )


class JobLocation(DomainModel):
    country_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    region: Label | None = None
    city: Label | None = None

    @model_validator(mode="after")
    def location_not_empty(self) -> Self:
        if not any((self.country_code, self.region, self.city)):
            raise ValueError("empty_location")
        return self


class JobCompensation(DomainModel):
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    period: Literal["hour", "day", "week", "month", "year"]
    minimum: Decimal | None = None
    maximum: Decimal | None = None

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        amounts = [amount for amount in (self.minimum, self.maximum) if amount is not None]
        if not amounts or any(not amount.is_finite() or amount <= 0 for amount in amounts):
            raise ValueError("invalid_compensation")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("invalid_compensation_range")
        return self


class JobPostingFacts(DomainModel):
    title: Label = Field(min_length=1)
    company: Label = Field(min_length=1)
    location: JobLocation | None = None
    work_mode: Literal["onsite", "hybrid", "remote"] | None = None
    remote_country_codes: tuple[str, ...]
    posted_on: date | None = None
    compensation: JobCompensation | None = None

    @field_validator("remote_country_codes")
    @classmethod
    def check_countries(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if tuple(sorted(set(value))) != value or any(not re.fullmatch(r"[A-Z]{2}", c) for c in value):
            raise ValueError("invalid_countries")
        return value


class JobFingerprint(DomainModel):
    company: str
    title: str
    location: JobLocation


class JobDescription(DomainModel):
    source: JobSourceKey
    text: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sanitizer_version: Literal[1]

    @model_validator(mode="after")
    def validate_text(self) -> Self:
        encoded = self.text.encode("utf-8")
        if len(encoded) > 131072 or hashlib.sha256(encoded).hexdigest() != self.sha256:
            raise ValueError("invalid_description")
        return self


class ProviderPosting(DomainModel):
    alias: JobAlias
    facts: JobPostingFacts
    description: str | None = None
    description_issue: Literal["missing", "oversize", "incomplete", "needs_human", "deferred"] | None = None
    apply_url: str | None = None
    requisition_id: str | None = None

    @model_validator(mode="after")
    def validate_description(self) -> Self:
        if self.alias.source.provider == "greenhouse" and self.apply_url != self.alias.url:
            raise ValueError("invalid_greenhouse_apply_url")
        if self.description_issue == "deferred" and self.alias.source.provider != "greenhouse":
            raise ValueError("invalid_description_state")  # only a board listing can defer its detail fetch
        if (self.description is None) == (self.description_issue is None):
            raise ValueError("invalid_description_state")
        if self.description is not None and (
            not self.description.strip() or len(self.description.encode("utf-8")) > 131072
        ):
            raise ValueError("invalid_description")
        return self


class JobEvidence(DomainModel):
    quote: str = Field(min_length=1, max_length=500)


class AdministrativeRequirement(DomainModel):
    kind: Literal["work_authorization", "sponsorship", "degree", "license", "other"]
    value: str = Field(min_length=1)
    country_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    importance: Literal["required", "preferred"]
    evidence: JobEvidence


class ProfessionalTerm(DomainModel):
    kind: Literal["skill", "role_experience", "domain_experience"]
    name: str = Field(min_length=1)
    minimum_years: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    evidence: JobEvidence


class ProfessionalGroup(DomainModel):
    importance: Literal["required", "preferred"]
    operator: Literal["all_of", "any_of"]
    terms: tuple[ProfessionalTerm, ...] = Field(min_length=1)
    evidence: JobEvidence


class ExperienceRequirement(DomainModel):
    kind: Literal["general", "role", "domain"]
    subject: str | None = None
    minimum_years: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    importance: Literal["required", "preferred"]
    evidence: JobEvidence

    @model_validator(mode="after")
    def check_subject(self) -> Self:
        if self.kind != "general" and not self.subject:
            raise ValueError("experience_requires_subject")
        return self


class JobRequirements(DomainModel):
    schema_version: Literal[1]
    coverage: Literal["requirements_found", "none_stated"]
    administrative: tuple[AdministrativeRequirement, ...]
    professional: tuple[ProfessionalGroup, ...]
    experience: tuple[ExperienceRequirement, ...]

    @model_validator(mode="after")
    def check_coverage(self) -> Self:
        has_items = bool(self.administrative or self.professional or self.experience)
        if has_items != (self.coverage == "requirements_found"):
            raise ValueError("inconsistent_coverage")
        return self


class JobRequirementsSnapshot(DomainModel):
    source: JobSourceKey
    description_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sanitizer_version: Literal[1]
    prompt_version: str = Field(min_length=1)
    model_contract: str = Field(min_length=1)
    requirements: JobRequirements


class TerminalJobRecord(DomainModel):
    status: Literal["APPLIED", "SKIPPED"]
    source: JobSourceKey
    fingerprint: JobFingerprint | None = None
    recorded_at: datetime

    @field_validator("recorded_at")
    @classmethod
    def utc_timestamp(cls, value: datetime) -> datetime:
        if value.utcoffset() != UTC.utcoffset(value):
            raise ValueError("timestamp_must_be_utc")
        return value


NonSkillKind = Literal[
    "degree",
    "experience",
    "portfolio",
    "tool_familiarity",
    "work_mode",
    "location",
    "domain",
    "other",
]


class NonSkillRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=False, frozen=True, hide_input_in_errors=True)

    kind: NonSkillKind
    line: str
    any_of: tuple[str, ...] = ()


class PostingAsks(DomainModel):
    """In-memory posting asks for the writer brief; never persisted (stage 29 D1)."""

    requirement_lines: tuple[str, ...] = ()
    duties: tuple[str, ...] = ()
    non_skill: tuple[NonSkillRequirement, ...] = ()
    degree: str | None = None
    min_years: float | None = Field(default=None, ge=0)


def employer_apply_url(key: str | None) -> str | None:
    """The employer apply URL an apply key keeps (a query and no fragment), else ``None``; one rule for all callers."""
    return f"https://{key}" if key and "?" in key and "#" not in key else None


class Job(DomainModel):
    schema_version: Literal[1]
    job_id: str = Field(min_length=1)
    revision: int = Field(gt=0)
    canonical_source: JobSourceKey
    aliases: tuple[JobAlias, ...] = Field(min_length=1)
    fingerprint: JobFingerprint | None = None
    posting: JobPostingFacts
    description: JobDescription | None = None
    requirements: JobRequirementsSnapshot | None = None
    terminal: TerminalJobRecord | None = None
    asks: PostingAsks = Field(default_factory=PostingAsks, exclude=True)

    @property
    def apply_page(self) -> str:
        """The employer apply URL kept in the apply key, else the board page."""
        if self.canonical_source.provider == "greenhouse":
            return next(alias.url for alias in self.aliases if alias.source == self.canonical_source)
        key = self.fingerprint.company if self.fingerprint and self.fingerprint.title == "apply-key" else ""
        return employer_apply_url(key) or self.aliases[0].url

    @model_validator(mode="after")
    def validate_ownership(self) -> Self:
        keys = [alias.source for alias in self.aliases]
        if len(keys) != len(set(keys)) or self.canonical_source not in keys:
            raise ValueError("invalid_alias_ownership")
        for item in (self.description, self.requirements, self.terminal):
            if item is not None and item.source not in keys:
                raise ValueError("invalid_source_ownership")
        if self.requirements and (
            not self.description
            or (
                self.requirements.source != self.description.source
                or self.requirements.description_sha256 != self.description.sha256
                or self.requirements.sanitizer_version != self.description.sanitizer_version
            )
        ):
            raise ValueError("invalid_requirements_provenance")
        return self


DegreeLevel = Literal["diploma", "bachelor", "master", "doctorate"]

SkipReason = Literal[
    "duplicate",
    "applied",
    "jd_unreachable",
    "jd_blocked",
    "jd_not_found",
    "jd_unavailable",
    "extraction_invalid",
    "hard_country",
    "hard_visa",
    "hard_clearance",
    "hard_years",
    "hard_degree",
    "skills_below_60",
    "no_required_skills",
    "outranked",
    "site_filtered",
]


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class SkillReq(DomainModel):
    name: Name
    min_years: float | None = Field(default=None, ge=0)


VerifiedSponsorship = Literal["offered", "not_offered", "", "unknown"]


class JobModel(DomainModel):
    model_config = ConfigDict(extra="forbid", strict=False, frozen=True, hide_input_in_errors=True)

    title: str = ""
    company: str = ""
    countries: tuple[str, ...] = ()
    sponsorship: VerifiedSponsorship = ""
    clearance_required: bool = False
    min_years: float | None = Field(default=None, ge=0)
    required_skills: tuple[SkillReq, ...] = ()
    preferred_skills: tuple[Name, ...] = ()
    requirements: tuple[str, ...] = ()
    stated_lines: tuple[str, ...] = ()  # requirement lines outside any preferred block; set by code
    duties: tuple[str, ...] = ()
    non_skill_requirements: tuple[NonSkillRequirement, ...] = ()
    degree: str | None = None


YearsStatus = Literal["met", "met_by_alternative", "missing", "unknown", "not_required"]
DegreeStatus = Literal["met", "met_expected", "met_by_alternative", "missing", "unknown", "not_required"]


class GroupMark(DomainModel):
    label: str
    importance: Literal["required", "preferred"]


class YearsCheck(DomainModel):
    required: float | None = None
    candidate: float | None = None
    status: YearsStatus = "not_required"


class DegreeCheck(DomainModel):
    required: str | None = None
    status: DegreeStatus = "not_required"


YearsReason = Literal["required", "preferred_ignored", "range_lower", "no_quote"]


class MatchResult(DomainModel):
    route: Literal["proceed", "skip"]
    reason: SkipReason | None = None
    coverage: float
    matched: tuple[GroupMark, ...] = ()
    missing: tuple[GroupMark, ...] = ()
    years: YearsCheck = Field(default_factory=YearsCheck)
    degree: DegreeCheck = Field(default_factory=DegreeCheck)
    duty_evidence: tuple[int, int] = (0, 0)
    years_reason: YearsReason = "no_quote"
    detail: str = ""


Route = Literal["drop", "close", "advance", "park"]
class JobChunks(DomainModel):
    about_company: str = ""
    responsibilities: str = ""
    requirements: str = ""
    skills: str = ""
    keywords: str = ""
    unlabeled: str = ""
