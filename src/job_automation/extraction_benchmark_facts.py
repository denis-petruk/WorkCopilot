"""Pure deterministic benchmark dataset contracts and factual scorer (zero LLM calls, zero I/O)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from job_automation.candidate.intake_contracts import ExtractedResume

SCORER_VERSION = "factual-scorer-v1"

SUPPORTED_RESUME_FIELDS: tuple[str, ...] = (
    "experience.company",
    "experience.title",
    "experience.start_date",
    "experience.end_date",
    "experience.highlights",
    "education.institution",
    "education.program",
    "education.credential",
    "credentials.name",
    "credentials.issuer",
    "credentials.date",
    "skills.name",
)

SUPPORTED_JOB_FIELDS: tuple[str, ...] = (
    "coverage",
    "administrative.kind",
    "administrative.value",
    "administrative.country_code",
    "administrative.importance",
    "professional.operator",
    "professional.importance",
    "professional.terms.kind",
    "professional.terms.name",
    "professional.terms.minimum_years",
    "experience.kind",
    "experience.subject",
    "experience.minimum_years",
    "experience.importance",
)

FactType = Literal[
    "employment_company",
    "employment_role",
    "employment_dates",
    "employment_highlight",
    "education_credential",
    "certification",
    "skill",
    "job_administrative",
    "job_professional_group",
    "job_experience",
]

FindingKind = Literal["missing", "changed", "invented", "misclassified", "needs_review"]
ScoreStatus = Literal["scored", "exact_empty_match", "provisional_needs_review", "unavailable"]

_NUMBER_WORDS: dict[str, str] = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "eleven": "11",
    "twelve": "12",
    "thirteen": "13",
    "fourteen": "14",
    "fifteen": "15",
    "sixteen": "16",
    "seventeen": "17",
    "eighteen": "18",
    "nineteen": "19",
    "twenty": "20",
}

_NUMBER_WORD_RE = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b")
_TECH_OR_WORD_RE = re.compile(r"[a-z0-9]+(?:[+#.][a-z0-9+#.]*)*|\.[a-z0-9]+")
_NUMERIC_UNIT_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*\+?\s*(years?|yrs?|months?|mos?)\b")


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class BenchmarkClaimReference(_StrictModel):
    claim_key: str = Field(min_length=1)
    source_anchor: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    fact_type: FactType
    expected_value: str = Field(min_length=1)
    unit: str | None = None
    accepted_equivalents: tuple[str, ...] = ()
    category: Literal["administrative", "professional", "experience"] | None = None
    group_operator: Literal["all_of", "any_of"] | None = None
    importance: Literal["required", "preferred"] | None = None
    evaluator_note: str | None = None


class BenchmarkCaseRecord(_StrictModel):
    case_id: str = Field(min_length=1)
    kind: Literal["resume", "job_requirements"]
    case_revision: int = Field(gt=0)
    source_text: str = Field(min_length=1)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    reference_claims: tuple[BenchmarkClaimReference, ...]

    @model_validator(mode="after")
    def _validate_digest_and_keys(self) -> Self:
        actual = hashlib.sha256(self.source_text.encode("utf-8")).hexdigest()
        if actual != self.source_sha256:
            raise ValueError("source_sha256_mismatch")
        keys = [claim.claim_key for claim in self.reference_claims]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate_claim_key")
        return self


class BenchmarkCaseBundle(_StrictModel):
    schema_version: Literal[1]
    split: Literal["tuning", "held_out"]
    dataset_id: str = Field(min_length=1)
    dataset_revision: str = Field(min_length=1)
    cases: tuple[BenchmarkCaseRecord, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_unique_case_ids(self) -> Self:
        ids = [case.case_id for case in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_case_id")
        return self


class ProjectedClaim(_StrictModel):
    entity_key: str
    fact_type: FactType
    value: str
    numeric_value: Decimal | None = None
    unit: str | None = None
    category: Literal["administrative", "professional", "experience"] | None = None
    group_operator: Literal["all_of", "any_of"] | None = None
    importance: Literal["required", "preferred"] | None = None
    is_free_text: bool = False


class FactualFinding(_StrictModel):
    finding_kind: FindingKind
    claim_key: str | None
    detail_code: str
    expected_summary: str | None
    observed_summary: str | None


class FactualScoreSummary(_StrictModel):
    scorer_version: str = SCORER_VERSION
    status: ScoreStatus
    matched_count: int = Field(ge=0)
    missing_count: int = Field(ge=0)
    changed_count: int = Field(ge=0)
    invented_count: int = Field(ge=0)
    misclassified_count: int = Field(ge=0)
    needs_review_count: int = Field(ge=0)
    accuracy: float | None = Field(default=None, ge=0.0, le=1.0)
    findings: tuple[FactualFinding, ...]
    projected_fields: tuple[str, ...]


class _AdminItemLike(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def value(self) -> str: ...
    @property
    def country_code(self) -> str | None: ...
    @property
    def importance(self) -> Literal["required", "preferred"]: ...


class _ProfTermLike(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def minimum_years(self) -> Decimal | float | None: ...


class _ProfGroupLike(Protocol):
    @property
    def importance(self) -> Literal["required", "preferred"]: ...
    @property
    def operator(self) -> Literal["all_of", "any_of"]: ...
    @property
    def terms(self) -> Sequence[_ProfTermLike]: ...


class _ExpItemLike(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def subject(self) -> str | None: ...
    @property
    def minimum_years(self) -> Decimal | float | None: ...
    @property
    def importance(self) -> Literal["required", "preferred"]: ...


class JobRequirementsLike(Protocol):
    @property
    def coverage(self) -> str: ...
    @property
    def administrative(self) -> Sequence[_AdminItemLike]: ...
    @property
    def professional(self) -> Sequence[_ProfGroupLike]: ...
    @property
    def experience(self) -> Sequence[_ExpItemLike]: ...


def normalize_text(text: str) -> str:
    """Normalize text via NFKC, casefold, number-word conversion, and tech-safe tokenization."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    folded = _NUMBER_WORD_RE.sub(lambda m: _NUMBER_WORDS[m.group(1)], folded)
    tokens: list[str] = []
    for raw in _TECH_OR_WORD_RE.findall(folded):
        token = raw.rstrip(".")
        if token:
            tokens.append(token)
    return " ".join(tokens)


def _normalize_unit(unit: str | None) -> str | None:
    if unit is None:
        return None
    norm = normalize_text(unit)
    if norm in {"year", "years", "yr", "yrs"}:
        return "years"
    if norm in {"month", "months", "mo", "mos"}:
        return "months"
    return norm or None


def _extract_numeric_unit(text: str) -> tuple[Decimal | None, str | None]:
    norm = normalize_text(text)
    match = _NUMERIC_UNIT_RE.search(norm)
    if not match:
        return None, None
    try:
        value = Decimal(match.group(1)).normalize()
    except InvalidOperation:
        return None, None
    return value, _normalize_unit(match.group(2))


def _to_decimal(value: Decimal | float | None) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value.normalize()
    return Decimal(str(value)).normalize()


def _format_decimal(value: Decimal) -> str:
    normalized = value.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _dedupe_claims(claims: Sequence[ProjectedClaim]) -> tuple[ProjectedClaim, ...]:
    seen: set[tuple[object, ...]] = set()
    unique: list[ProjectedClaim] = []
    for claim in claims:
        key = (
            claim.fact_type,
            normalize_text(claim.entity_key),
            normalize_text(claim.value),
            claim.numeric_value,
            _normalize_unit(claim.unit),
            claim.category,
            claim.group_operator,
            claim.importance,
            claim.is_free_text,
        )
        if key not in seen:
            seen.add(key)
            unique.append(claim)
    return tuple(unique)


def project_resume_claims(output: ExtractedResume) -> tuple[ProjectedClaim, ...]:
    """Project an ExtractedResume into normalized atomic claims."""
    projected: list[ProjectedClaim] = []
    for exp in output.experience or ():
        company_key = normalize_text(exp.company)
        projected.append(
            ProjectedClaim(
                entity_key=company_key,
                fact_type="employment_company",
                value=exp.company,
            )
        )
        projected.append(
            ProjectedClaim(
                entity_key=company_key,
                fact_type="employment_role",
                value=exp.title,
            )
        )
        if exp.start_date or exp.end_date:
            date_val = f"{exp.start_date or ''} to {exp.end_date or ''}".strip()
            projected.append(
                ProjectedClaim(
                    entity_key=company_key,
                    fact_type="employment_dates",
                    value=date_val,
                )
            )
        for highlight in exp.highlights or ():
            if highlight.strip():
                num, unit = _extract_numeric_unit(highlight)
                projected.append(
                    ProjectedClaim(
                        entity_key=company_key,
                        fact_type="employment_highlight",
                        value=highlight,
                        numeric_value=num,
                        unit=unit,
                        is_free_text=True,
                    )
                )
    for edu in output.education or ():
        inst_key = normalize_text(edu.institution)
        parts = [p for p in (edu.credential, edu.program) if p and p.strip()]
        value = " in ".join(parts) if parts else edu.institution
        projected.append(
            ProjectedClaim(
                entity_key=inst_key,
                fact_type="education_credential",
                value=value,
            )
        )
    for cred in output.credentials or ():
        cred_key = normalize_text(cred.name)
        projected.append(
            ProjectedClaim(
                entity_key=cred_key,
                fact_type="certification",
                value=cred.name,
            )
        )
    for skill in output.skills or ():
        skill_key = normalize_text(skill.name)
        projected.append(
            ProjectedClaim(
                entity_key=skill_key,
                fact_type="skill",
                value=skill.name,
            )
        )
    return _dedupe_claims(projected)


def project_job_requirements_claims(output: JobRequirementsLike) -> tuple[ProjectedClaim, ...]:
    """Project JobRequirements or JobRequirementsDTO into normalized atomic claims."""
    projected: list[ProjectedClaim] = []
    for admin in output.administrative:
        entity_key = normalize_text(f"{admin.kind}:{admin.country_code or ''}")
        val = f"{admin.value} ({admin.country_code})" if admin.country_code else admin.value
        projected.append(
            ProjectedClaim(
                entity_key=entity_key,
                fact_type="job_administrative",
                value=val,
                category="administrative",
                importance=admin.importance,
            )
        )
    for group in output.professional:
        # Coalesce duplicate identical terms within a group before projecting.
        term_keys: dict[tuple[str, Decimal | None], str] = {}
        for term in group.terms:
            norm_name = normalize_text(term.name)
            years = _to_decimal(term.minimum_years)
            label = f"{norm_name} ({_format_decimal(years)} years)" if years is not None else norm_name
            term_keys[(norm_name, years)] = label
        sorted_names = sorted({k[0] for k in term_keys})
        sorted_labels = [term_keys[k] for k in sorted(term_keys, key=lambda x: (x[0], x[1] or Decimal(-1)))]
        group_years: Decimal | None = None
        distinct_years = {k[1] for k in term_keys if k[1] is not None}
        if len(distinct_years) == 1:
            group_years = next(iter(distinct_years))
        projected.append(
            ProjectedClaim(
                entity_key=",".join(sorted_names),
                fact_type="job_professional_group",
                value=" + ".join(sorted_labels),
                numeric_value=group_years,
                unit="years" if group_years is not None else None,
                category="professional",
                group_operator=group.operator,
                importance=group.importance,
            )
        )
    for exp in output.experience:
        subj = normalize_text(exp.subject) if exp.subject else normalize_text(exp.kind)
        years = _to_decimal(exp.minimum_years)
        base_label = exp.subject or exp.kind
        val = f"{base_label} ({_format_decimal(years)} years)" if years is not None else base_label
        projected.append(
            ProjectedClaim(
                entity_key=subj,
                fact_type="job_experience",
                value=val,
                numeric_value=years,
                unit="years" if years is not None else None,
                category="experience",
                importance=exp.importance,
            )
        )
    return _dedupe_claims(projected)


def _reference_accepted_values(ref: BenchmarkClaimReference) -> set[str]:
    values = {normalize_text(ref.expected_value)}
    for eq in ref.accepted_equivalents:
        values.add(normalize_text(eq))
    return values


def _reference_entity_keys(ref: BenchmarkClaimReference) -> set[str]:
    keys = {normalize_text(ref.subject)}
    if ref.fact_type in {"employment_company", "certification", "skill"}:
        keys.update(_reference_accepted_values(ref))
    if ref.fact_type == "job_professional_group":
        # Normalize comma-separated subject terms in sorted order.
        parts = sorted(normalize_text(p) for p in ref.subject.split(",") if normalize_text(p))
        if parts:
            keys.add(",".join(parts))
    return keys


def _numeric_matches(ref: BenchmarkClaimReference, obs: ProjectedClaim) -> bool:
    ref_num, ref_unit = _extract_numeric_unit(ref.expected_value)
    if ref_num is None and ref.unit is not None:
        # Check if expected_value itself is a bare number.
        try:
            ref_num = Decimal(normalize_text(ref.expected_value)).normalize()
            ref_unit = _normalize_unit(ref.unit)
        except InvalidOperation:
            pass
    if ref_num is None and obs.numeric_value is None:
        return True
    if ref_num is not None and obs.numeric_value is not None:
        return ref_num == obs.numeric_value and _normalize_unit(ref_unit or ref.unit) == _normalize_unit(obs.unit)
    return False


def _job_metadata_matches(ref: BenchmarkClaimReference, obs: ProjectedClaim) -> bool:
    if ref.category is not None and obs.category != ref.category:
        return False
    if ref.group_operator is not None and obs.group_operator != ref.group_operator:
        return False
    if ref.importance is not None and obs.importance != ref.importance:
        return False
    return True


def _value_matches(ref: BenchmarkClaimReference, obs: ProjectedClaim) -> bool:
    accepted = _reference_accepted_values(ref)
    if normalize_text(obs.value) in accepted:
        return _numeric_matches(ref, obs)
    if ref.fact_type == "job_professional_group":
        # Allow matching if term names + years match accepted forms.
        obs_norm = normalize_text(obs.value)
        if obs_norm in accepted:
            return _numeric_matches(ref, obs)
    return False


def _entity_matches(ref: BenchmarkClaimReference, obs: ProjectedClaim) -> bool:
    if ref.fact_type != obs.fact_type:
        return False
    ref_keys = _reference_entity_keys(ref)
    obs_key = normalize_text(obs.entity_key)
    if obs_key in ref_keys:
        return True
    if ref.fact_type == "job_professional_group":
        obs_parts = set(obs_key.split(",")) if obs_key else set()
        for key in ref_keys:
            ref_parts = set(key.split(",")) if key else set()
            if obs_parts and obs_parts == ref_parts:
                return True
    return False


def _score_claims(
    references: tuple[BenchmarkClaimReference, ...],
    observed: tuple[ProjectedClaim, ...],
    projected_fields: tuple[str, ...],
) -> FactualScoreSummary:
    findings: list[FactualFinding] = []
    matched = 0
    missing = 0
    changed = 0
    invented = 0
    misclassified = 0
    needs_review = 0

    used_obs: set[int] = set()
    unmatched_refs: list[BenchmarkClaimReference] = []

    # Pass 1: Exact value + metadata match on matching (fact_type, entity).
    for ref in references:
        hit_idx: int | None = None
        for idx, obs in enumerate(observed):
            if idx in used_obs:
                continue
            if _entity_matches(ref, obs) and _value_matches(ref, obs) and _job_metadata_matches(ref, obs):
                hit_idx = idx
                break
        if hit_idx is not None:
            used_obs.add(hit_idx)
            matched += 1
        else:
            unmatched_refs.append(ref)

    # Pass 2: Same (fact_type, entity) with metadata mismatch (misclassified) or value/numeric change (changed).
    still_unmatched_refs: list[BenchmarkClaimReference] = []
    for ref in unmatched_refs:
        candidate_idx: int | None = None
        is_misclassified = False
        for idx, obs in enumerate(observed):
            if idx in used_obs:
                continue
            if not _entity_matches(ref, obs):
                continue
            if _value_matches(ref, obs) and not _job_metadata_matches(ref, obs):
                candidate_idx = idx
                is_misclassified = True
                break
            if candidate_idx is None:
                candidate_idx = idx
        if candidate_idx is not None:
            obs = observed[candidate_idx]
            used_obs.add(candidate_idx)
            if is_misclassified or (
                ref.fact_type.startswith("job_") and not _job_metadata_matches(ref, obs) and _numeric_matches(ref, obs)
            ):
                misclassified += 1
                findings.append(
                    FactualFinding(
                        finding_kind="misclassified",
                        claim_key=ref.claim_key,
                        detail_code="job_metadata_mismatch",
                        expected_summary=(
                            f"{ref.expected_value} [op={ref.group_operator}, imp={ref.importance}]"
                        ),
                        observed_summary=(
                            f"{obs.value} [op={obs.group_operator}, imp={obs.importance}]"
                        ),
                    )
                )
            else:
                changed += 1
                findings.append(
                    FactualFinding(
                        finding_kind="changed",
                        claim_key=ref.claim_key,
                        detail_code="value_or_numeric_changed",
                        expected_summary=ref.expected_value,
                        observed_summary=obs.value,
                    )
                )
        else:
            still_unmatched_refs.append(ref)

    # Pass 3: Remaining unmatched references are missing.
    for ref in still_unmatched_refs:
        missing += 1
        findings.append(
            FactualFinding(
                finding_kind="missing",
                claim_key=ref.claim_key,
                detail_code=f"missing_{ref.fact_type}",
                expected_summary=ref.expected_value,
                observed_summary=None,
            )
        )

    # Pass 4: Remaining unmatched observed claims -> invented (structured) or needs_review (free text).
    # Avoid double-counting child claims of an already-flagged invented employer.
    invented_companies: set[str] = set()
    for idx, obs in enumerate(observed):
        if idx in used_obs:
            continue
        if obs.fact_type == "employment_company":
            invented_companies.add(normalize_text(obs.entity_key))
            invented += 1
            findings.append(
                FactualFinding(
                    finding_kind="invented",
                    claim_key=None,
                    detail_code="invented_employer",
                    expected_summary=None,
                    observed_summary=obs.value,
                )
            )
    for idx, obs in enumerate(observed):
        if idx in used_obs or obs.fact_type == "employment_company":
            continue
        if (
            obs.fact_type in {"employment_role", "employment_dates", "employment_highlight"}
            and normalize_text(obs.entity_key) in invented_companies
        ):
            continue
        if obs.is_free_text:
            needs_review += 1
            findings.append(
                FactualFinding(
                    finding_kind="needs_review",
                    claim_key=None,
                    detail_code="unrecognized_free_text",
                    expected_summary=None,
                    observed_summary=obs.value,
                )
            )
        else:
            invented += 1
            findings.append(
                FactualFinding(
                    finding_kind="invented",
                    claim_key=None,
                    detail_code=f"invented_{obs.fact_type}",
                    expected_summary=None,
                    observed_summary=obs.value,
                )
            )

    denom = matched + missing + changed + invented + misclassified
    if denom == 0 and needs_review == 0:
        status: ScoreStatus = "exact_empty_match"
        accuracy: float | None = None
    else:
        accuracy = (matched / denom) if denom > 0 else None
        status = "provisional_needs_review" if needs_review > 0 else "scored"

    return FactualScoreSummary(
        scorer_version=SCORER_VERSION,
        status=status,
        matched_count=matched,
        missing_count=missing,
        changed_count=changed,
        invented_count=invented,
        misclassified_count=misclassified,
        needs_review_count=needs_review,
        accuracy=accuracy,
        findings=tuple(findings),
        projected_fields=projected_fields,
    )


def score_resume_extraction(
    case: BenchmarkCaseRecord,
    output: ExtractedResume | None,
) -> FactualScoreSummary:
    """Deterministically score an ExtractedResume against a BenchmarkCaseRecord."""
    if output is None:
        return FactualScoreSummary(
            scorer_version=SCORER_VERSION,
            status="unavailable",
            matched_count=0,
            missing_count=0,
            changed_count=0,
            invented_count=0,
            misclassified_count=0,
            needs_review_count=0,
            accuracy=None,
            findings=(),
            projected_fields=SUPPORTED_RESUME_FIELDS,
        )
    observed = project_resume_claims(output)
    return _score_claims(case.reference_claims, observed, SUPPORTED_RESUME_FIELDS)


def score_job_requirements_extraction(
    case: BenchmarkCaseRecord,
    output: JobRequirementsLike | None,
) -> FactualScoreSummary:
    """Deterministically score JobRequirements or JobRequirementsDTO against a BenchmarkCaseRecord."""
    if output is None:
        return FactualScoreSummary(
            scorer_version=SCORER_VERSION,
            status="unavailable",
            matched_count=0,
            missing_count=0,
            changed_count=0,
            invented_count=0,
            misclassified_count=0,
            needs_review_count=0,
            accuracy=None,
            findings=(),
            projected_fields=SUPPORTED_JOB_FIELDS,
        )
    observed = project_job_requirements_claims(output)
    return _score_claims(case.reference_claims, observed, SUPPORTED_JOB_FIELDS)


__all__ = [
    "SCORER_VERSION",
    "SUPPORTED_RESUME_FIELDS",
    "SUPPORTED_JOB_FIELDS",
    "FactType",
    "FindingKind",
    "ScoreStatus",
    "BenchmarkClaimReference",
    "BenchmarkCaseRecord",
    "BenchmarkCaseBundle",
    "ProjectedClaim",
    "FactualFinding",
    "FactualScoreSummary",
    "JobRequirementsLike",
    "normalize_text",
    "project_resume_claims",
    "project_job_requirements_claims",
    "score_resume_extraction",
    "score_job_requirements_extraction",
]
