"""Eligibility-gated 1-100 Candidate-to-Job matching."""

from __future__ import annotations

import re

from domain.candidate import EDUCATION_RANK, Candidate, Seniority
from domain.job import Job
from domain.matching import MatchReport
from domain.text import normalize_text

_SENIORITY_RANK: dict[Seniority, int] = {
    "Intern": 1,
    "Entry": 2,
    "Junior": 3,
    "Mid": 4,
    "Senior": 5,
    "Lead": 6,
}

_REMOTE_COUNTRY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "US",
        re.compile(
            r"\b(?:(?:remote\s*[-–—:/(]*\s*)?(?:u\.?s\.?a?\.?|united\s+states)\s*(?:only|residents?\s+only|based)|"
            r"must\s+(?:reside|be\s+(?:located|based))\s+in\s+(?:the\s+)?(?:u\.?s\.?a?\.?|united\s+states))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "CA",
        re.compile(
            r"\b(?:(?:remote\s*[-–—:/(]*\s*)?(?:canada|canadian)\s*(?:only|residents?\s+only|based)|"
            r"must\s+(?:reside|be\s+(?:located|based))\s+in\s+canada)\b",
            re.IGNORECASE,
        ),
    ),
)

_NO_SPONSORSHIP_RE = re.compile(
    r"\b(?:no\s+(?:visa\s+|work\s+)?sponsorship|"
    r"without\s+(?:visa\s+|work\s+)?sponsorship|"
    r"(?:do|will|can)\s*not\s+(?:provide\s+|offer\s+)?(?:visa\s+|work\s+)?sponsor(?:ship)?|"
    r"unable\s+to\s+sponsor|not\s+able\s+to\s+sponsor|"
    r"sponsorship\s+(?:is\s+)?not\s+(?:available|offered|provided))\b",
    re.IGNORECASE,
)


def _infer_restricted_country(job: Job) -> str | None:
    """Return an explicit country code from job.location or remote country-restriction clauses."""
    if job.location and job.location.country_code:
        return job.location.country_code
    haystack = " ".join(
        part
        for part in (
            job.title,
            job.location.city if job.location else None,
            job.location.province if job.location else None,
            job.company_summary,
            *job.responsibilities,
            *job.alternative_qualifications,
        )
        if part
    )
    for code, pattern in _REMOTE_COUNTRY_PATTERNS:
        if pattern.search(haystack):
            return code
    return None


def _has_no_sponsorship_clause(job: Job) -> bool:
    """Return True when the job states it does not offer visa/work sponsorship."""
    haystack = " ".join(
        part
        for part in (
            job.title,
            job.company_summary,
            *job.responsibilities,
            *job.alternative_qualifications,
        )
        if part
    )
    return bool(_NO_SPONSORSHIP_RE.search(haystack))


def _evaluate_eligibility(candidate: Candidate, job: Job) -> tuple[list[str], list[str]]:
    """Separate hard mandatory failures (`no-apply`) from unestablished qualifications (`review` cap)."""
    hard_blockers: list[str] = []
    review_flags: list[str] = []

    is_remote_job = bool(job.is_remote or job.work_mode == "Remote")
    job_country = _infer_restricted_country(job)

    # 1. Work authorization & remote country-restriction gate
    auth = {wa.country_code: wa.authorized for wa in candidate.work_authorizations}
    if job_country:
        if auth.get(job_country) is False:
            hard_blockers.append(f"Not authorized to work in {job_country}.")
        elif (
            is_remote_job
            and auth.get(job_country) is not True
            and candidate.location is not None
            and candidate.location.country_code
            and candidate.location.country_code != job_country
        ):
            hard_blockers.append(
                f"Remote job restricted to {job_country} (candidate in {candidate.location.country_code})."
            )

    # 1b. Sponsorship conflict gate
    if _has_no_sponsorship_clause(job):
        countries = [job_country] if job_country else ["CA", "US"]
        sponsorship = [candidate.sponsorship_for(cc) for cc in countries]
        if job_country:
            if sponsorship[0] is True:
                hard_blockers.append("Job states no sponsorship, but candidate requires sponsorship.")
            elif sponsorship[0] is None:
                review_flags.append("Sponsorship requirement is not established in profile.")
        elif all(value is True for value in sponsorship):
            hard_blockers.append("Job states no sponsorship, but candidate requires sponsorship.")
        elif not all(value is False for value in sponsorship):
            review_flags.append("Sponsorship requirement or job country is not established in profile.")

    # 2. Non-remote location gate (country/province mismatch -> hard blocker; distant city -> review)
    if not is_remote_job and job.location and candidate.location:
        if job.location.country_code and candidate.location.country_code:
            if job.location.country_code != candidate.location.country_code:
                hard_blockers.append(
                    f"Country mismatch ({job.location.country_code} vs {candidate.location.country_code})."
                )
        if job.location.province and candidate.location.province:
            if job.location.province != candidate.location.province:
                hard_blockers.append(
                    f"Province/state mismatch ({job.location.province} vs {candidate.location.province})."
                )
            elif (
                job.location.city
                and candidate.location.city
                and normalize_text(job.location.city) != normalize_text(candidate.location.city)
            ):
                mode_label = job.work_mode or "non-remote"
                review_flags.append(
                    f"Same-province city difference ({job.location.city} vs {candidate.location.city}) "
                    f"for {mode_label} role."
                )

    # 3. Seniority gap
    if candidate.seniority and job.seniority:
        if _SENIORITY_RANK[job.seniority] - _SENIORITY_RANK[candidate.seniority] >= 2:
            hard_blockers.append(f"Seniority gap ({candidate.seniority} vs {job.seniority}).")

    # 4. Mandatory education
    if job.education_required is not None:
        cand_rank = candidate.highest_education_rank()
        req_rank = EDUCATION_RANK[job.education_required]
        if cand_rank is None:
            review_flags.append(f"Mandatory education ({job.education_required}) not established in profile.")
        elif cand_rank < req_rank:
            review_flags.append(f"Education below stated requirement ({job.education_required}).")

    # 5. Minimum years of experience (non-overlapping interval calculation)
    if job.min_years_experience is not None:
        years = candidate.estimated_years_experience()
        if years is None:
            review_flags.append(f"Experience duration unknown (requires {job.min_years_experience:g}+ years).")
        elif years < job.min_years_experience:
            review_flags.append(
                f"Estimated experience ({years:g} yrs) below stated minimum ({job.min_years_experience:g} yrs)."
            )

    # 6. Mandatory certifications & OR-alternative clauses
    if job.alternative_qualifications:
        for clause in job.alternative_qualifications:
            if not candidate.has_certification(clause):
                review_flags.append(f"Alternative qualification not established: {clause}.")
    elif job.certifications:
        missing_certs = [c for c in job.certifications if not candidate.has_certification(c)]
        if missing_certs:
            review_flags.append(f"Certification not established: {', '.join(missing_certs)}.")

    # 7. Required languages
    if job.languages:
        missing_langs = [lang for lang in job.languages if not candidate.has_language(lang)]
        if missing_langs:
            review_flags.append(f"Language requirement not established: {', '.join(missing_langs)}.")

    return hard_blockers, review_flags


def match_candidate_to_job(candidate: Candidate, job: Job) -> MatchReport:
    """Compute a 1-100 score and route into no-apply (<20), review (<75 or unestablished gate), or apply (>=75)."""
    required = list(dict.fromkeys(job.required_skills))
    preferred = list(dict.fromkeys(job.preferred_skills))

    matched_req = [s for s in required if candidate.has_skill(s)]
    related_req = [s for s in required if s not in matched_req and candidate.has_related_skill(s)]
    missing_req = [s for s in required if s not in matched_req]
    matched_pref = [s for s in preferred if candidate.has_skill(s)]

    earned, possible = 0.0, 0.0
    if required:
        possible += 80.0
        earned += 80.0 * (len(matched_req) / len(required))
    if preferred:
        possible += 20.0
        earned += 20.0 * (len(matched_pref) / len(preferred))

    raw_score = round((earned / possible) * 100.0) if possible > 0 else 50
    score = max(1, min(100, raw_score))

    hard_blockers, review_flags = _evaluate_eligibility(candidate, job)
    if related_req:
        review_flags.append(f"Ambiguously related required skills need review: {', '.join(related_req)}.")

    reasons = [*hard_blockers, *review_flags]
    if required:
        reasons.append(f"Matched {len(matched_req)}/{len(required)} required skills.")
    if missing_req:
        reasons.append(f"Missing required: {', '.join(missing_req[:5])}.")

    if hard_blockers or score < 20:
        decision = "no-apply"
    elif score < 75 or review_flags:
        decision = "review"
    else:
        decision = "apply"

    return MatchReport(
        score=score,
        decision=decision,  # type: ignore[arg-type]
        matched_skills=list(dict.fromkeys([*matched_req, *matched_pref])),
        missing_required=missing_req,
        reasons=reasons,
    )
