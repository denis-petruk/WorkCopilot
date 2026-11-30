"""Tailored résumé and cover letter domain models with contextual factual validation."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from domain.candidate import Candidate, Outcome
from domain.job import Job
from domain.text import NUMBER_RE, contains_whole_term, normalize_text

BANNED_PHRASES: tuple[str, ...] = (
    "passionate",
    "leverage",
    "synergy",
    "i am confident that",
    "grounded in",
    "drive impact",
    "cutting-edge",
    "fast-paced environment",
    "i am writing to apply",
    "although i have not",
    "although i haven't",
    "my resume does not",
    "i don't have experience",
    "i do not have experience",
    "thrilled",
    "seamless",
    "testament to",
    "spearheaded",
    "aligns directly",
    "unique blend",
)

MetricKey = Literal[
    "truthfulness",
    "evidence_coverage",
    "metric_density",
    "jd_term_coverage",
    "term_discipline",
    "ats_text_ratio",
    "cliche_free",
    "section_completeness",
]

METRIC_SPEC: dict[MetricKey, tuple[float, int, bool]] = {
    "truthfulness": (1.00, 25, True),
    "evidence_coverage": (0.90, 15, False),
    "metric_density": (0.40, 15, False),
    "jd_term_coverage": (0.60, 15, False),
    "term_discipline": (0.85, 10, False),
    "ats_text_ratio": (0.98, 10, True),
    "cliche_free": (1.00, 5, True),
    "section_completeness": (1.00, 5, True),
}
METRIC_KEYS: tuple[MetricKey, ...] = tuple(METRIC_SPEC)


class MetricBand(BaseModel):
    """One measured quality metric with its canonical floor and pass flag."""

    model_config = ConfigDict(frozen=True)

    key: MetricKey
    value: float = Field(ge=0.0, le=1.0)
    floor: float = Field(ge=0.0, le=1.0)
    passed: bool
    hard: bool

    @model_validator(mode="after")
    def require_consistent_pass(self) -> Self:
        if self.passed != (self.value >= self.floor - 1e-9):
            raise ValueError("MetricBand.passed must equal value >= floor")
        return self


_LEGAL_CLAIM_RE = re.compile(
    r"\b(?:authorized to work|right to work|work authorization|visa status|citizenship|sponsorship required)\b",
    re.IGNORECASE,
)
_OVERCLAIM_SENIORITY_RE = re.compile(r"\b(?:expert|seasoned|veteran)\b", re.IGNORECASE)

_SKILL_GROUP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Data & SQL",
        re.compile(
            r"\b(?:sql|t-sql|postgres\w*|sql server|mysql|sqlite|database|data warehouse|etl|pandas|numpy|"
            r"spark|pyspark|airflow|dbt|power bi|tableau|excel|forecast\w*|data model\w*|schema|normaliz\w*|"
            r"data validation|data quality|analytics|snowflake|databricks)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Languages & backend",
        re.compile(
            r"\b(?:python|c#|c\+\+|typescript|javascript|java|golang|go|rust|ruby|php|fastapi|flask|django|"
            r"asp\.net|rest|microservice\w*|api|backend|entity framework|\.net)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Cloud & delivery",
        re.compile(
            r"\b(?:azure|aws|gcp|docker|kubernetes|ci/cd|git|github|gitlab|vercel|terraform|devops|"
            r"deployment|netlify|linux)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "AI / LLM",
        re.compile(
            r"\b(?:openai|llm|langchain|langgraph|prompt\w*|agent\w*|pytorch|tensorflow|mcp|claude|n8n|"
            r"rag|embedding\w*|machine learning|ai)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Testing",
        re.compile(r"\b(?:pytest|unittest|xunit|mstest|tdd|testing|test automation|playwright|jest)\b", re.IGNORECASE),
    ),
    (
        "Frontend & mobile",
        re.compile(r"\b(?:react|html|css|vite|redux|frontend|xaml|maui|wpf|blazor)\b", re.IGNORECASE),
    ),
)


def _compose_headline(title: str, matched_skills: Sequence[str], candidate: Candidate) -> str:
    """Append up to three confirmed matched skills to a bare target-role headline."""
    if any(separator in title for separator in (" — ", " – ", " | ")):
        return title
    picks: list[str] = []
    seen: set[str] = set()
    for skill in matched_skills:
        cleaned = " ".join(skill.split())
        key = normalize_text(cleaned)
        if not cleaned or len(cleaned) > 30 or key in seen or not candidate.has_skill(cleaned):
            continue
        picks.append(cleaned)
        seen.add(key)
        if len(picks) == 3:
            break
    return f"{title} — {', '.join(picks)}" if picks else title


def _group_skills(
    skills: Sequence[str],
    matched_skills: Sequence[str] = (),
) -> list[tuple[str, str]]:
    """Group flat candidate skills into ATS category rows, matched job terms first inside each row."""
    matched_norm = {normalize_text(skill) for skill in matched_skills}
    grouped: dict[str, list[str]] = {label: [] for label, _ in _SKILL_GROUP_PATTERNS}
    extra: list[str] = []
    seen: set[str] = set()
    for skill in skills:
        cleaned = " ".join(skill.split())
        key = normalize_text(cleaned).lstrip(".")
        if not cleaned or key in seen:
            continue
        seen.add(key)
        for label, pattern in _SKILL_GROUP_PATTERNS:
            if pattern.search(cleaned):
                grouped[label].append(cleaned)
                break
        else:
            extra.append(cleaned)

    rows: list[tuple[str, str]] = []
    for label, _ in _SKILL_GROUP_PATTERNS:
        items = sorted(grouped[label], key=lambda item: normalize_text(item) not in matched_norm)
        if items:
            rows.append((label, ", ".join(items)))
    if extra:
        items = sorted(extra, key=lambda item: normalize_text(item) not in matched_norm)
        rows.append(("Additional", ", ".join(items)))
    return rows


_RISE_WORDS = re.compile(r"\b(?:increas\w*|improv\w*|boost\w*|grew|grow\w*|rais\w*|higher|faster|gain\w*)\b", re.I)
_DECREASE_WORDS = re.compile(r"\b(?:reduc\w*|decreas\w*|cut\w*|lower\w*|slash\w*|sav\w*|drop\w*|fewer)\b", re.I)
_UNIT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "%": ("%", "percent", "percentage"),
    "percent": ("%", "percent", "percentage"),
    "$": ("$", "dollar", "dollars", "cad", "usd"),
    "cad": ("$", "cad", "dollar", "dollars"),
    "usd": ("$", "usd", "dollar", "dollars"),
    "ms": ("ms", "millisecond", "milliseconds"),
    "s": ("s", "sec", "second", "seconds"),
    "minutes": ("min", "mins", "minute", "minutes"),
    "hours": ("hr", "hrs", "hour", "hours"),
    "days": ("day", "days", "business days"),
    "months": ("mo", "month", "months"),
    "x": ("x", "times", "fold"),
    "users": ("user", "users", "customer", "customers"),
    "clients": ("client", "clients", "account", "accounts", "customer", "customers"),
    "patients": ("patient", "patients", "case", "cases"),
    "students": ("student", "students", "learner", "learners"),
    "employees": ("employee", "employees", "staff", "people"),
}


def _unit_tokens(unit: str | None) -> tuple[str, ...]:
    if not unit:
        return ()
    norm = normalize_text(unit)
    return _UNIT_SYNONYMS.get(norm, (norm,))


def _unit_present_in_sentence(low: str, unit: str) -> bool:
    if unit == "%":
        return "%" in low
    if unit == "$":
        return "$" in low
    return contains_whole_term(low, unit)


def _number_matches_outcome_context(sentence: str, number: str, outcomes: Sequence[Outcome]) -> bool:
    """Validate that `number` in `sentence` matches an Outcome's unit and change direction."""
    matching = [o for o in outcomes if o.numeric_str() == number]
    if not matching:
        return False
    low = sentence.casefold()
    for outcome in matching:
        units = _unit_tokens(outcome.evaluation_type)
        unit_ok = not units or any(_unit_present_in_sentence(low, u) for u in units)
        if not unit_ok:
            continue
        if outcome.change_type == "decrease" and _RISE_WORDS.search(low) and not _DECREASE_WORDS.search(low):
            continue
        if outcome.change_type == "rise" and _DECREASE_WORDS.search(low) and not _RISE_WORDS.search(low):
            continue
        return True
    return False


def _validate_numbers_in_context(
    text: str,
    candidate: Candidate,
    label: str,
    *,
    scoped_outcomes: Sequence[Outcome] | None = None,
) -> list[str]:
    """Validate numeric claims against Candidate outcomes and verified numbers in context."""
    errors: list[str] = []
    all_nums = candidate.factual_numbers()
    outcomes = list(scoped_outcomes) if scoped_outcomes is not None else [o for _, o in candidate.outcome_facts()]
    outcome_nums = {o.numeric_str() for o in outcomes}

    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text.replace("**", "")):
        if not sentence.strip():
            continue
        for raw_num in set(NUMBER_RE.findall(sentence)):
            num = raw_num.replace(",", "")
            if num not in all_nums:
                errors.append(f"{label} contains number absent from Candidate: {raw_num}")
            elif num in outcome_nums and not _number_matches_outcome_context(sentence, num, outcomes):
                errors.append(
                    f"{label} uses verified number {raw_num} with mismatched unit or direction: '{sentence.strip()}'"
                )
    return errors


def _check_factual_errors(text: str, candidate: Candidate, label: str) -> list[str]:
    """Critical factual checks: invented/miscontextualized numbers and legal claims."""
    errors = _validate_numbers_in_context(text, candidate, label)
    if _LEGAL_CLAIM_RE.search(text.casefold()):
        errors.append(f"{label} contains a legal work-authorization claim")
    return errors


def _check_style_warnings(text: str, label: str) -> list[str]:
    """Non-factual style/formatting checks (clichés)."""
    low = text.casefold()
    return [f"{label} contains banned phrase: '{phrase}'" for phrase in BANNED_PHRASES if phrase in low]


class TailoredResume(BaseModel):
    """Tailored résumé narrative mapped directly onto Candidate's verified roles and projects."""

    headline: str = Field(min_length=1, description="Concise target-role headline grounded in Candidate skills.")
    summary: str = Field(min_length=20, description="2-3 line summary (35-60 words) tailored to the Job.")
    skills: list[str] = Field(
        default_factory=list,
        description="Ordered list of Candidate skills with matched job skills first.",
    )
    experience_bullets: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Mapping of exact Candidate.experience_keys() entry -> 2-4 tailored impact bullets.",
    )
    project_bullets: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Mapping of exact Candidate.projects name -> 1-3 tailored impact bullets.",
    )

    def _unique_company_keys(self, candidate: Candidate) -> set[str]:
        counts: dict[str, int] = {}
        for exp in candidate.experience:
            key = normalize_text(exp.company)
            counts[key] = counts.get(key, 0) + 1
        return {company for company, count in counts.items() if count == 1}

    def _bullets_for_experience(
        self,
        exp_by_key: dict[str, list[str]],
        unique_companies: set[str],
        unique_key: str,
        company: str,
    ) -> list[str] | None:
        bullets = exp_by_key.get(normalize_text(unique_key))
        if bullets is None and normalize_text(company) in unique_companies:
            bullets = exp_by_key.get(normalize_text(company))
        return bullets

    def validate_factual(self, candidate: Candidate) -> list[str]:
        """Return critical factual errors (ungrounded numbers, unsupported skills, legal claims)."""
        errors: list[str] = []
        header_text = f"{self.headline}\n{self.summary}"
        errors.extend(_check_factual_errors(header_text, candidate, "Resume"))

        exp_by_key = {
            normalize_text(k): exp for k, exp in zip(candidate.experience_keys(), candidate.experience, strict=True)
        }
        unique_companies = self._unique_company_keys(candidate)

        for key, bullets in self.experience_bullets.items():
            norm_key = normalize_text(key)
            exp = exp_by_key.get(norm_key)
            if exp is None and norm_key not in unique_companies:
                errors.append(f"Resume experience_bullets key '{key}' does not match Candidate.experience_keys()")
            scoped = exp.outcomes if exp else None
            for bullet in bullets:
                errors.extend(_validate_numbers_in_context(bullet, candidate, f"Resume[{key}]", scoped_outcomes=scoped))
                if _LEGAL_CLAIM_RE.search(bullet.casefold()):
                    errors.append(f"Resume[{key}] contains a legal work-authorization claim")

        proj_by_key = {normalize_text(p.name): p for p in candidate.projects}
        for key, bullets in self.project_bullets.items():
            proj = proj_by_key.get(normalize_text(key))
            scoped = proj.outcomes if proj else None
            for bullet in bullets:
                errors.extend(_validate_numbers_in_context(bullet, candidate, f"Resume[{key}]", scoped_outcomes=scoped))
                if _LEGAL_CLAIM_RE.search(bullet.casefold()):
                    errors.append(f"Resume[{key}] contains a legal work-authorization claim")

        unsupported = [s for s in self.skills if not candidate.has_skill(s)]
        if unsupported:
            errors.append(f"Resume lists unsupported skills not confirmed in Candidate: {', '.join(unsupported)}")
        return errors

    def validate_style(self, candidate: Candidate | None = None) -> list[str]:
        """Return style/formatting warnings (clichés, early-career overclaims, and sparse bullets)."""
        body = "\n".join(
            [
                self.headline,
                self.summary,
                *(b for bullets in self.experience_bullets.values() for b in bullets),
                *(b for bullets in self.project_bullets.values() for b in bullets),
            ]
        )
        warnings = _check_style_warnings(body, "Resume")
        if candidate is not None:
            if candidate.seniority in {"Intern", "Entry", "Junior"} and _OVERCLAIM_SENIORITY_RE.search(
                f"{self.headline}\n{self.summary}"
            ):
                warnings.append(
                    f"Resume uses senior-level self-description ('Expert'/'Seasoned'/'Veteran') "
                    f"inconsistent with {candidate.seniority} seniority"
                )
            exp_by_key = {normalize_text(k): v for k, v in self.experience_bullets.items()}
            unique_companies = self._unique_company_keys(candidate)
            for unique_key, exp in zip(candidate.experience_keys(), candidate.experience, strict=True):
                bullets = self._bullets_for_experience(exp_by_key, unique_companies, unique_key, exp.company)
                if bullets is not None and len(exp.key_takeaways) >= 2 and len(bullets) < 2:
                    warnings.append(
                        f"Resume[{unique_key}] has only {len(bullets)} bullet(s) "
                        f"despite {len(exp.key_takeaways)} source takeaways (target 2-4)"
                    )
            if len(self.summary.split()) < 30:
                warnings.append(
                    f"Resume summary is too short ({len(self.summary.split())} words; target 45-65 words)"
                )
            narrative_words = len(body.split())
            if len(candidate.experience) >= 2 and narrative_words < 200:
                warnings.append(
                    f"Resume body is too sparse ({narrative_words} words; "
                    "target 280-420 words across summary & bullets)"
                )
        return warnings

    def validate_voice(self, candidate: Candidate) -> list[str]:
        """Return warnings when the summary slips into third-person biography instead of résumé voice."""
        summary = self.summary.casefold()
        problems: list[str] = []
        names = (
            normalize_text(candidate.first_name),
            normalize_text(candidate.last_name),
            normalize_text(candidate.full_name),
        )
        if any(name and contains_whole_term(summary, name) for name in names):
            problems.append("Resume summary refers to the candidate by name; use implied first person")
        if re.search(r"\b(?:he|she|his|her|him)\b", summary):
            problems.append("Resume summary uses third-person pronouns; use implied first person")
        return problems

    def validate_against(self, candidate: Candidate) -> list[str]:
        """Return combined factual errors and style warnings."""
        return [*self.validate_factual(candidate), *self.validate_style(candidate)]

    def keyword_coverage(self, matched_skills: Sequence[str]) -> tuple[float, list[str]]:
        """Measure share of supported matched job skills present in tailored résumé text."""
        if not matched_skills:
            return 1.0, []
        full_text = normalize_text(
            " ".join(
                [
                    self.headline,
                    self.summary,
                    *self.skills,
                    *(b for bullets in self.experience_bullets.values() for b in bullets),
                    *(b for bullets in self.project_bullets.values() for b in bullets),
                ]
            )
        )
        missing: list[str] = []
        for skill in dict.fromkeys(matched_skills):
            norm = normalize_text(skill)
            if norm and not contains_whole_term(full_text, norm):
                missing.append(skill)
        ratio = (len(matched_skills) - len(missing)) / len(matched_skills)
        return round(ratio, 3), missing

    def ensure_supported_skills(self, candidate: Candidate, matched_skills: Sequence[str]) -> TailoredResume:
        """Deterministically add any missing confirmed matched skills to `skills` without an LLM call."""
        _, missing = self.keyword_coverage(matched_skills)
        existing = {normalize_text(x) for x in self.skills}
        additions = [s for s in missing if candidate.has_skill(s) and normalize_text(s) not in existing]
        if not additions:
            return self
        return self.model_copy(update={"skills": [*additions, *self.skills]})

    def to_render_dict(self, candidate: Candidate, matched_skills: Sequence[str] = ()) -> dict[str, Any]:
        """Merge tailored bullets onto Candidate's verified roles, projects, education, and certs."""
        exp_by_key = {normalize_text(k): v for k, v in self.experience_bullets.items()}
        proj_by_key = {normalize_text(k): v for k, v in self.project_bullets.items()}
        unique_companies = self._unique_company_keys(candidate)

        experience = []
        for unique_key, exp in zip(candidate.experience_keys(), candidate.experience, strict=True):
            bullets = self._bullets_for_experience(exp_by_key, unique_companies, unique_key, exp.company)
            experience.append(
                {
                    "title": exp.title,
                    "company": exp.company,
                    "location": exp.location,
                    "dates": " – ".join(p for p in (exp.start, exp.end) if p),
                    "bullets": bullets or exp.key_takeaways[:4],
                }
            )

        projects = [
            {
                "name": proj.name,
                "stack": ", ".join(s.name for s in proj.skills if s.status != "Missing"),
                "link": proj.link or "",
                "bullets": proj_by_key.get(normalize_text(proj.name)) or proj.key_takeaways[:3],
            }
            for proj in candidate.projects
        ]
        education = [
            {
                "degree": " — ".join(p for p in (edu.degree, edu.field_of_study) if p) or edu.school,
                "school": edu.school,
                "dates": " – ".join(p for p in (edu.start, edu.end) if p),
            }
            for edu in candidate.education
        ]
        certifications = [
            f"{c.name} ({c.date_achieved})" if c.date_achieved else c.name for c in candidate.certifications
        ]
        confirmed_skills = [s.name for s in candidate.skills if s.status != "Missing"]
        # Keep every confirmed skill (the LLM list cannot shrink it) inside the existing density cap.
        skill_list = list(dict.fromkeys([*self.skills, *confirmed_skills]))[:24]
        skill_rows = _group_skills(skill_list, matched_skills)

        return {
            "name": candidate.full_name,
            "contact": candidate.contact_lines(),
            "headline": _compose_headline(self.headline, matched_skills, candidate),
            "summary": self.summary,
            "skills": skill_rows,
            "experience": experience,
            "projects": projects,
            "education": education,
            "certifications": certifications,
        }


class CoverLetter(BaseModel):
    """Clean five-slot cover letter with contextual validation and render serialization."""

    hook: str = Field(min_length=20, description="45-55 words tying role, company, and candidate interests together.")
    deep_story: str = Field(min_length=30, description="80-95 words on the strongest matching role and outcome.")
    second_proof: str = Field(min_length=20, description="65-80 words on a second matching project or skill.")
    logistics: str = Field(min_length=15, description="35-45 words on location/start alignment and team fit.")
    close: str = Field(min_length=10, description="20-25 words direct closing without signoff.")

    @property
    def paragraphs(self) -> list[str]:
        parts = (self.hook, self.deep_story, self.second_proof, self.logistics, self.close)
        return [p.strip() for p in parts if p.strip()]

    def word_count(self) -> int:
        return len(" ".join(self.paragraphs).split())

    def validate_factual(self, candidate: Candidate) -> list[str]:
        """Return critical factual errors (ungrounded/miscontextualized numbers, legal claims)."""
        return _check_factual_errors("\n".join(self.paragraphs), candidate, "Cover letter")

    def validate_style(self) -> list[str]:
        """Return style/formatting warnings (clichés, word count bounds, and 'I ' sentence-start ratio)."""
        text = "\n".join(self.paragraphs)
        warnings = _check_style_warnings(text, "Cover letter")
        words = self.word_count()
        if not 180 <= words <= 360:
            warnings.append(f"Cover letter has {words} words (target 230-310)")
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]
        if sentences:
            i_starts = sum(1 for s in sentences if re.match(r"^I\b", s))
            if i_starts / len(sentences) > 0.40:
                warnings.append(
                    f"Cover letter starts {i_starts}/{len(sentences)} sentences with 'I' (keep <= 40%)"
                )
        return warnings

    def validate_against(self, candidate: Candidate) -> list[str]:
        """Return combined factual errors and style warnings."""
        return [*self.validate_factual(candidate), *self.validate_style()]

    def to_render_dict(self, candidate: Candidate, job: Job) -> dict[str, Any]:
        return {
            "name": candidate.full_name,
            "contact": candidate.contact_lines(),
            "date": date.today().strftime("%B %d, %Y"),
            "company": job.company,
            "role": job.title,
            "greeting": "Dear Hiring Team,",
            "paragraphs": self.paragraphs,
            "signoff": "Sincerely,",
        }


class TailoringDelta(BaseModel):
    """Bounded LLM résumé delta grounded in Candidate; the cover letter has its own 5-slot schema."""

    summary: str
    experience_bullets: dict[str, list[str]]
    project_bullets: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Mapping of exact Candidate.projects name -> 2-3 tailored impact bullets.",
    )
    supported_skills: list[str]


class TailoringAuditReport(BaseModel):
    """Audit gate requiring every rule to pass and exactly 1 rendered page."""

    rule_results: dict[str, bool]
    page_count: Literal[1]
    passed: bool

    @model_validator(mode="after")
    def require_complete_pass(self) -> Self:
        if self.page_count != 1:
            raise ValueError("TailoringAuditReport requires page_count == 1.")
        if not self.rule_results:
            raise ValueError("TailoringAuditReport requires non-empty rule_results.")
        if not all(self.rule_results.values()):
            failed = [name for name, ok in self.rule_results.items() if not ok]
            raise ValueError(f"TailoringAuditReport failed rules: {', '.join(failed)}")
        if self.passed is not True:
            raise ValueError("TailoringAuditReport requires passed is True.")
        return self


def _bullet_owner(candidate: Candidate, key: str) -> tuple[set[str], list[str]]:
    """Return the owning outcome numbers and confirmed skill names for a bullet key."""
    norm = normalize_text(key)
    exp_keys = candidate.experience_keys()
    owner = next((e for k, e in zip(exp_keys, candidate.experience, strict=True) if normalize_text(k) == norm), None)
    if owner is None:
        unique = [e for e in candidate.experience if normalize_text(e.company) == norm]
        owner = unique[0] if len(unique) == 1 else None
    project = next((p for p in candidate.projects if normalize_text(p.name) == norm), None)
    outcomes = [o for o in (*getattr(owner, "outcomes", ()), *getattr(project, "outcomes", ()))]
    skills = [s.name for s in (*getattr(owner, "skills", ()), *getattr(project, "skills", ())) if s.status != "Missing"]
    return {o.numeric_str() for o in outcomes}, skills


def _quality_terms(job: Job) -> list[str]:
    """Return deduped required+preferred JD terms in first-seen spelling."""
    seen: dict[str, str] = {}
    for term in (*job.required_skills, *job.preferred_skills):
        cleaned = " ".join(term.split())
        key = normalize_text(cleaned)
        if key and key not in seen:
            seen[key] = cleaned
    return list(seen.values())


def _term_occurrences(term: str, norm_text: str) -> int:
    return len(re.findall(rf"(?<!\w){re.escape(normalize_text(term))}(?!\w)", norm_text))


def _compact_ratio(pdf_text: str, resume_text: str) -> float:
    pdf = "".join(pdf_text.replace("**", "").split())
    resume = "".join(resume_text.replace("**", "").split())
    return min(1.0, len(pdf) / max(1, len(resume)))


class ResumeQualityReport(BaseModel):
    """Eight deterministic quality bands, one weighted score, and repair hints."""

    metrics: list[MetricBand] = Field(min_length=8, max_length=8)
    quality_score: int = Field(ge=0, le=100)
    hard_floors_passed: bool
    repair_hints: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_canonical_metric_order(self) -> Self:
        keys = tuple(metric.key for metric in self.metrics)
        if keys != METRIC_KEYS:
            raise ValueError("ResumeQualityReport.metrics must list exactly the eight canonical keys in order")
        return self

    @classmethod
    def evaluate(
        cls,
        *,
        candidate: Candidate,
        job: Job,
        delta: TailoringDelta,
        letter: CoverLetter | None = None,
        pdf_text: str,
        page_count: int = 1,
    ) -> ResumeQualityReport:
        """Measure the eight metrics from candidate, job, delta, letter, and PDF text (0 tokens)."""
        resume = TailoredResume(
            headline=job.title or "Resume",
            summary=delta.summary,
            skills=list(delta.supported_skills),
            experience_bullets=delta.experience_bullets,
            project_bullets=delta.project_bullets,
        )
        bullet_pairs = [*delta.experience_bullets.items(), *delta.project_bullets.items()]
        resume_text = "\n".join(
            [delta.summary, *delta.supported_skills, *(b for _, bullets in bullet_pairs for b in bullets)]
        )
        norm_text = normalize_text(resume_text)
        values: dict[MetricKey, float] = {
            "truthfulness": cls._truthfulness(resume, candidate, letter),
            "evidence_coverage": cls._coverage(candidate, bullet_pairs, quantified=False),
            "metric_density": cls._coverage(candidate, bullet_pairs, quantified=True),
            "jd_term_coverage": cls._jd_coverage(job, norm_text),
            "term_discipline": cls._term_discipline(job, norm_text),
            "ats_text_ratio": _compact_ratio(pdf_text, resume_text),
            "cliche_free": cls._cliche_free(norm_text),
            "section_completeness": cls._section_completeness(candidate, job, delta, bullet_pairs),
        }
        metrics = [
            MetricBand(
                key=key,
                value=round(values[key], 3),
                floor=METRIC_SPEC[key][0],
                passed=values[key] >= METRIC_SPEC[key][0] - 1e-9,
                hard=METRIC_SPEC[key][2],
            )
            for key in METRIC_KEYS
        ]
        score = round(sum(METRIC_SPEC[key][1] * values[key] for key in METRIC_KEYS))
        hints = [
            f"{m.key}: {m.value:.3f} < {m.floor:.2f}" + ("" if m.hard else " (soft)")
            for m in metrics
            if not m.passed
        ]
        return cls(
            metrics=metrics,
            quality_score=max(0, min(100, score)),
            hard_floors_passed=all(m.passed for m in metrics if m.hard) and page_count == 1,
            repair_hints=hints,
        )

    @staticmethod
    def _truthfulness(resume: TailoredResume, candidate: Candidate, letter: CoverLetter | None) -> float:
        if resume.validate_factual(candidate):
            return 0.0
        if letter is not None and letter.validate_factual(candidate):
            return 0.0
        return 1.0

    @staticmethod
    def _coverage(candidate: Candidate, bullet_pairs: list[tuple[str, list[str]]], *, quantified: bool) -> float:
        total = sum(len(bullets) for _, bullets in bullet_pairs)
        hits = 0
        for key, bullets in bullet_pairs:
            numbers, skills = _bullet_owner(candidate, key)
            for bullet in bullets:
                norm_bullet = normalize_text(bullet.replace("**", ""))
                if quantified:
                    hits += bool({n.replace(",", "") for n in NUMBER_RE.findall(bullet.replace("**", ""))} & numbers)
                else:
                    hits += any(contains_whole_term(norm_bullet, normalize_text(s)) for s in skills) or bool(
                        {n.replace(",", "") for n in NUMBER_RE.findall(bullet.replace("**", ""))} & numbers
                    )
        return hits / max(1, total)

    @staticmethod
    def _jd_coverage(job: Job, norm_text: str) -> float:
        terms = _quality_terms(job)
        if not terms:
            return 1.0
        present = [t for t in terms if contains_whole_term(norm_text, normalize_text(t))]
        return len(present) / len(terms)

    @staticmethod
    def _term_discipline(job: Job, norm_text: str) -> float:
        occurrences = [_term_occurrences(term, norm_text) for term in _quality_terms(job)]
        total = sum(occurrences)
        excess = sum(max(0, count - 3) for count in occurrences)
        return 1.0 if total == 0 else max(0.0, 1.0 - excess / total)

    @staticmethod
    def _cliche_free(norm_text: str) -> float:
        hits = sum(1 for phrase in BANNED_PHRASES if phrase in norm_text)
        return max(0.0, 1.0 - hits / 5)

    @staticmethod
    def _section_completeness(
        candidate: Candidate, job: Job, delta: TailoringDelta, bullet_pairs: list[tuple[str, list[str]]]
    ) -> float:
        checks = [
            bool(job.title.strip()),
            bool(delta.summary.strip()),
            any(bullets for _, bullets in bullet_pairs),
            bool(delta.supported_skills),
        ]
        if candidate.education:
            checks.append(True)
        return sum(checks) / len(checks)


class ResumeSummary(BaseModel):
    """Read-only metadata for one résumé available to the Setup screen."""

    resume_id: str = Field(min_length=16, max_length=16, pattern=r"^[a-f0-9]{16}$")
    filename: str = Field(min_length=1, max_length=200)
    size_bytes: int = Field(ge=1, le=25 * 1024 * 1024)
    modified_at: datetime


class ApplicationPackage(BaseModel):
    """Rendered 1-page résumé and optional cover letter PDF backed by a passing audit."""

    resume_pdf: Path
    cover_letter_pdf: Path | None = None
    audit: TailoringAuditReport
    quality: ResumeQualityReport
    warnings: list[str] = Field(default_factory=list)
