"""Unified tailoring use cases with weighted evidence selection, proof anchoring, and M5 prompt diet."""

from __future__ import annotations

import json
from collections.abc import Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, TypeVar

from pydantic import ValidationError

from application.ports import ApplicationPackageRenderer, DocumentRenderer, LLMClient
from application.prompts import (
    REPAIR_DOCUMENT_PROMPT,
    REPAIR_QUALITY_PROMPT,
    TAILOR_COVER_LETTER_PROMPT,
    TAILOR_RESUME_PROMPT,
)
from domain.candidate import Candidate
from domain.job import Job
from domain.matching import MatchReport
from domain.tailoring import ApplicationPackage, CoverLetter, TailoredResume, TailoringDelta
from domain.text import contains_whole_term, normalize_text

TailoredDoc = TypeVar("TailoredDoc", TailoredResume, CoverLetter)


class QualityFloorError(Exception):
    """Raised when a hard quality floor still fails after the one shared repair."""

    def __init__(self, metric: str) -> None:
        self.metric = metric
        super().__init__(f"quality_floor:{metric}")


def _first_failing_hard_key(package: ApplicationPackage) -> str:
    """Return the first hard metric that failed, or the page-count rule as a fallback."""
    for metric in package.quality.metrics:
        if metric.hard and not metric.passed:
            return metric.key
    return "page_count"


def build_tailoring_context(
    candidate: Candidate,
    job: Job,
    report: MatchReport,
    *,
    for_cover_letter: bool = False,
) -> dict[str, str]:
    """Deterministically rank candidate evidence by weighted job fit and pre-pair cover letter proof anchors."""
    matched = report.matched_skills

    ranked_exp = sorted(
        zip(candidate.experience_keys(), candidate.experience, strict=True),
        key=lambda pair: pair[1].relevance_score(
            matched,
            required_skills=job.required_skills,
            preferred_skills=job.preferred_skills,
            responsibilities=job.responsibilities,
        ),
        reverse=True,
    )
    ranked_proj = sorted(
        candidate.projects,
        key=lambda proj: proj.relevance_score(
            matched,
            required_skills=job.required_skills,
            preferred_skills=job.preferred_skills,
            responsibilities=job.responsibilities,
        ),
        reverse=True,
    )

    # Mirror exact JD matched skill spellings first, then remaining confirmed skills (deduplicated)
    matched_norm = {normalize_text(m) for m in matched}
    extras = [
        s.name
        for s in candidate.skills
        if s.status != "Missing" and normalize_text(s.name) not in matched_norm
    ]
    ordered_skills = list(dict.fromkeys([*matched, *extras]))[:20]

    candidate_payload: dict[str, object] = {
        "name": candidate.full_name,
        "seniority": candidate.seniority,
        "location": candidate.location.city if candidate.location else None,
        "skills": ordered_skills,
        "experience": [
            {
                "key": key,
                "company": exp.company,
                "title": exp.title,
                "dates": f"{exp.start} - {exp.end}".strip(" -"),
                "relevance": exp.relevance_score(
                    matched,
                    required_skills=job.required_skills,
                    preferred_skills=job.preferred_skills,
                    responsibilities=job.responsibilities,
                ),
                "skills": [s.name for s in exp.skills if s.status != "Missing"],
                "outcomes": [
                    f"{o.change_type} {o.numeric_str()}{o.evaluation_type or ''} via {o.skill}: {o.process}"
                    for o in exp.outcomes
                ],
                "takeaways": exp.key_takeaways,
            }
            for key, exp in ranked_exp[: (2 if for_cover_letter else 4)]
        ],
        "projects": [
            {
                "name": proj.name,
                "relevance": proj.relevance_score(
                    matched,
                    required_skills=job.required_skills,
                    preferred_skills=job.preferred_skills,
                    responsibilities=job.responsibilities,
                ),
                "skills": [s.name for s in proj.skills if s.status != "Missing"],
                "outcomes": [
                    f"{o.change_type} {o.numeric_str()}{o.evaluation_type or ''} via {o.skill}: {o.process}"
                    for o in proj.outcomes
                ],
                "takeaways": proj.key_takeaways,
            }
            for proj in ranked_proj[: (2 if for_cover_letter else 3)]
        ],
    }

    job_payload: dict[str, object] = {
        "title": job.title,
        "company": job.company,
        "required_skills": job.required_skills,
        "preferred_skills": job.preferred_skills,
        "responsibilities": job.responsibilities[:6],
    }
    if for_cover_letter:
        # Pre-pair two distinct proof anchors (deep_story vs second_proof) to prevent résumé repetition
        anchor_candidates: list[dict[str, object]] = [
            {"kind": "experience", "label": f"{exp.title} @ {exp.company}", "key": key}
            for key, exp in ranked_exp[:2]
        ] + [
            {"kind": "project", "label": proj.name, "key": proj.name}
            for proj in ranked_proj[:2]
        ]
        candidate_payload["proof_anchors"] = {
            "deep_story": {
                "evidence": anchor_candidates[0] if len(anchor_candidates) >= 1 else None,
                "responsibility": job.responsibilities[0] if len(job.responsibilities) >= 1 else None,
            },
            "second_proof": {
                "evidence": anchor_candidates[1] if len(anchor_candidates) >= 2 else None,
                "responsibility": job.responsibilities[1] if len(job.responsibilities) >= 2 else None,
            },
        }
        job_payload.update(
            {
                "location": job.location.city if job.location else None,
                "work_mode": job.work_mode,
                "start_term": job.start_term,
                "company_summary": job.company_summary,
                "company_values": job.company_values,
            }
        )

    # Prompt diet: omit `missing_required` so the writer never hallucinates or apologizes for gaps
    compact_match = json.dumps(
        {"score": report.score, "decision": report.decision, "matched_skills": report.matched_skills},
        ensure_ascii=False,
    )

    return {
        "candidate_context": json.dumps(candidate_payload, ensure_ascii=False),
        "interests": ", ".join(candidate.interests) or "None specified",
        "job_context": json.dumps(job_payload, ensure_ascii=False),
        "match_json": compact_match,
    }


async def _generate_and_repair(
    prompt_template: object,
    schema: type[TailoredDoc],
    candidate: Candidate,
    job: Job,
    report: MatchReport,
    *,
    llm: LLMClient,
    num_predict: int,
) -> tuple[TailoredDoc, list[str]]:
    """Generate, deterministically backfill matched skills, and repair only on factual or multi-warning drafts."""
    ctx = build_tailoring_context(candidate, job, report, for_cover_letter=(schema is CoverLetter))
    prompt = prompt_template.format(**ctx)  # type: ignore[attr-defined]
    document = await llm.invoke(prompt, schema, model_env="MODEL_WRITER", num_predict=num_predict)

    if isinstance(document, TailoredResume):
        document = document.ensure_supported_skills(candidate, report.matched_skills)

    factual_errors = document.validate_factual(candidate)
    style_warnings = (
        document.validate_style(candidate) if isinstance(document, TailoredResume) else document.validate_style()
    )
    voice_warnings = document.validate_voice(candidate) if isinstance(document, TailoredResume) else []

    # Reserve 1-shot LLM repair for factual/voice errors or multi-warning drafts (skip for 1 minor style nit)
    if factual_errors or voice_warnings or len(style_warnings) >= 2:
        repair_prompt = REPAIR_DOCUMENT_PROMPT.format(
            errors="\n".join(f"- {err}" for err in (*factual_errors, *style_warnings, *voice_warnings)),
            candidate_context=ctx["candidate_context"],
            interests=ctx["interests"],
            job_context=ctx["job_context"],
            previous_json=document.model_dump_json(),
        )
        document = await llm.invoke(repair_prompt, schema, model_env="MODEL_WRITER", num_predict=num_predict)
        if isinstance(document, TailoredResume):
            document = document.ensure_supported_skills(candidate, report.matched_skills)

    return document, document.validate_against(candidate)


async def tailor_resume(
    candidate: Candidate,
    job: Job,
    report: MatchReport,
    *,
    llm: LLMClient,
    renderer: DocumentRenderer | None = None,
    output_pdf: Path | str | None = None,
) -> tuple[TailoredResume, list[str]]:
    """Generate, validate, backfill supported keywords, and optionally render a 1-page ATS résumé."""
    resume, warnings = await _generate_and_repair(
        TAILOR_RESUME_PROMPT, TailoredResume, candidate, job, report, llm=llm, num_predict=2048
    )
    if output_pdf is not None:
        if renderer is None:
            raise ValueError("Provide a DocumentRenderer when output_pdf is set")
        renderer.render("resume", resume.to_render_dict(candidate, matched_skills=report.matched_skills), output_pdf)
    return resume, warnings


async def tailor_cover_letter(
    candidate: Candidate,
    job: Job,
    report: MatchReport,
    *,
    llm: LLMClient,
    renderer: DocumentRenderer | None = None,
    output_pdf: Path | str | None = None,
) -> tuple[CoverLetter, list[str]]:
    """Generate, validate, and optionally render a 1-page five-slot cover letter."""
    letter, warnings = await _generate_and_repair(
        TAILOR_COVER_LETTER_PROMPT, CoverLetter, candidate, job, report, llm=llm, num_predict=1536
    )
    if output_pdf is not None:
        if renderer is None:
            raise ValueError("Provide a DocumentRenderer when output_pdf is set")
        renderer.render("letter", letter.to_render_dict(candidate, job), output_pdf)
    return letter, warnings


_TAILOR_DELTA_PREFIX = (
    "KEYWORDS: resume tailoring delta, truthful bullets, ATS keywords\n"
    "Produce a TailoringDelta JSON grounded strictly in <candidate_context>. "
    "Use exact matched_skills spellings in supported_skills, key experience_bullets using the "
    "exact 'key' strings from <candidate_context> experience entries, key project_bullets using the "
    "exact project 'name' strings (never put a project under experience_bullets), never name job-only systems "
    "or vendors absent from <candidate_context>, avoid banned clichés, write "
    "summary as implied first person (no candidate name, no he/she/his/her/him) opening with the target "
    "role and 2-3 core tools. Résumé content only: the cover letter is drafted separately, "
    "so never write cover-letter paragraphs here.\n"
)

def _backfill_delta_skills(
    delta: TailoringDelta,
    candidate: Candidate,
    matched_skills: list[str],
) -> TailoringDelta:
    """Deterministically prepend confirmed matched skills absent from `delta.supported_skills`."""
    existing = {normalize_text(s) for s in delta.supported_skills}
    additions = [s for s in matched_skills if candidate.has_skill(s) and normalize_text(s) not in existing]
    if not additions:
        return delta
    return delta.model_copy(update={"supported_skills": [*additions, *delta.supported_skills]})


def _match_project_name(raw_key: str, candidate: Candidate) -> str | None:
    """Return the exact Candidate project name for an LLM-reformatted key, or None."""
    norm_key = normalize_text(raw_key)
    exact = {normalize_text(project.name): project.name for project in candidate.projects}
    if norm_key in exact:
        return exact[norm_key]
    matches = [
        project.name
        for project in candidate.projects
        if normalize_text(project.name) and normalize_text(project.name) in norm_key
    ]
    return matches[0] if len(matches) == 1 else None


def _canonicalize_project_bullets(
    project_bullets: dict[str, list[str]],
    candidate: Candidate,
) -> dict[str, list[str]]:
    """Map reformatted project keys onto exact `Candidate.projects` names and dedupe bullets."""
    remapped: dict[str, list[str]] = {}
    for raw_key, bullets in project_bullets.items():
        target_key = _match_project_name(raw_key, candidate) or raw_key
        merged = remapped.setdefault(target_key, [])
        for bullet in bullets:
            if bullet not in merged:
                merged.append(bullet)
    return remapped


def _split_misplaced_project_bullets(
    experience_bullets: dict[str, list[str]],
    candidate: Candidate,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Move bullets the model keyed by a project name out of `experience_bullets`."""
    kept: dict[str, list[str]] = {}
    moved: dict[str, list[str]] = {}
    for key, bullets in experience_bullets.items():
        project_name = _match_project_name(key, candidate)
        if project_name is None:
            kept[key] = bullets
        else:
            moved.setdefault(project_name, []).extend(bullets)
    return kept, moved


_FUZZY_KEY_RATIO = 0.85
_FUZZY_KEY_MARGIN = 0.05


def _fuzzy_key_match(norm_key: str, canon_pairs: list[tuple[str, object]]) -> str | None:
    """Return the single closest canonical role key for a misspelled LLM key, or None if ambiguous."""
    scored = sorted(
        ((SequenceMatcher(None, norm_key, normalize_text(key)).ratio(), key) for key, _ in canon_pairs),
        reverse=True,
    )
    if not scored or scored[0][0] < _FUZZY_KEY_RATIO:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < _FUZZY_KEY_MARGIN:
        return None
    return scored[0][1]


def _canonicalize_experience_bullets(
    experience_bullets: dict[str, list[str]],
    candidate: Candidate,
) -> dict[str, list[str]]:
    """Map reformatted keys for real candidate roles onto canonical `Candidate.experience_keys()`."""
    canon_pairs = list(zip(candidate.experience_keys(), candidate.experience, strict=True))
    exact_map = {normalize_text(k): k for k, _ in canon_pairs}
    remapped: dict[str, list[str]] = {}

    for raw_key, bullets in experience_bullets.items():
        norm_key = normalize_text(raw_key)
        target_key = exact_map.get(norm_key)
        if target_key is None:
            matches = [
                (k, exp)
                for k, exp in canon_pairs
                if normalize_text(exp.company) and normalize_text(exp.company) in norm_key
            ]
            if len(matches) > 1:
                by_title = [
                    (k, exp)
                    for k, exp in matches
                    if normalize_text(exp.title) and normalize_text(exp.title) in norm_key
                ]
                matches = by_title or matches
            if len(matches) > 1:
                by_start = [
                    (k, exp)
                    for k, exp in matches
                    if normalize_text(exp.start) and normalize_text(exp.start) in norm_key
                ]
                matches = by_start or matches
            target_key = matches[0][0] if len(matches) == 1 else raw_key
            if target_key == raw_key:
                target_key = _fuzzy_key_match(norm_key, canon_pairs) or raw_key

        merged = remapped.setdefault(target_key, [])
        for bullet in bullets:
            if bullet not in merged:
                merged.append(bullet)
    return remapped


def _normalize_tailoring_delta(
    delta: TailoringDelta,
    candidate: Candidate,
    matched_skills: list[str],
) -> TailoringDelta:
    """Apply deterministic skill backfill, experience key canonicalization, and project split."""
    delta = _backfill_delta_skills(delta, candidate, matched_skills)
    experience_bullets, project_bullets = _split_misplaced_project_bullets(delta.experience_bullets, candidate)
    for key, bullets in delta.project_bullets.items():
        project_bullets.setdefault(key, []).extend(bullets)
    return delta.model_copy(
        update={
            "experience_bullets": _canonicalize_experience_bullets(experience_bullets, candidate),
            "project_bullets": _canonicalize_project_bullets(project_bullets, candidate),
        }
    )


def _unconfirmed_job_terms(text: str, candidate: Candidate, job: Job) -> list[str]:
    """Return job-only tools/systems named in `text` that the candidate has not evidenced."""
    return [
        term
        for term in dict.fromkeys([*job.required_skills, *job.preferred_skills])
        if term
        and not candidate.has_skill(term)
        and not candidate.has_related_skill(term)
        and contains_whole_term(text, term)
    ]


def _inspect_tailoring_delta(
    delta: TailoringDelta,
    candidate: Candidate,
    job: Job,
) -> tuple[dict[str, bool], list[str], list[str]]:
    """Split TailoringDelta checks into blocking factual errors and non-fatal style warnings."""
    try:
        resume = TailoredResume(
            headline=job.title,
            summary=delta.summary,
            skills=delta.supported_skills,
            experience_bullets=delta.experience_bullets,
            project_bullets=delta.project_bullets,
        )
        factual_errors = resume.validate_factual(candidate)
        style_warnings = [*resume.validate_style(candidate), *resume.validate_voice(candidate)]
    except ValidationError as exc:
        factual_errors = [f"Resume schema validation failed: {exc.errors()[0]['msg']}"]
        style_warnings = []

    resume_text = "\n".join(
        [
            delta.summary,
            *(bullet for bullets in delta.experience_bullets.values() for bullet in bullets),
            *(bullet for bullets in delta.project_bullets.values() for bullet in bullets),
        ]
    )
    unsupported = _unconfirmed_job_terms(resume_text, candidate, job)
    if unsupported:
        factual_errors.append(f"Resume names job tools absent from Candidate: {', '.join(unsupported)}")

    return {"factual_resume": not factual_errors}, factual_errors, style_warnings


def audit_tailoring_delta(
    delta: TailoringDelta,
    candidate: Candidate,
    job: Job,
) -> tuple[dict[str, bool], list[str]]:
    """Validate blocking résumé factual rules from `docs/tailoring_audit.md` on a TailoringDelta."""
    rule_results, blocking_errors, _ = _inspect_tailoring_delta(delta, candidate, job)
    return rule_results, blocking_errors


REJECTED_COVER_LETTER_FILENAME = "_rejected_cover_letter.json"


def dump_rejected_cover_letter(
    output_dir: Path,
    *,
    errors: Sequence[str],
    draft: dict[str, Any] | None,
) -> Path | None:
    """Persist a rejected cover-letter draft for offline debugging; never raise on I/O failure."""
    raw_dir = Path(output_dir)
    if ".." in raw_dir.parts:
        return None
    try:
        target_dir = raw_dir.expanduser().absolute()
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / REJECTED_COVER_LETTER_FILENAME
        path.write_text(
            json.dumps({"errors": list(errors), "draft": draft}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        return None
    return path


async def _draft_cover_letter(
    candidate: Candidate,
    job: Job,
    report: MatchReport,
    *,
    llm: LLMClient,
    output_dir: Path,
) -> tuple[CoverLetter | None, list[str]]:
    """Draft the letter through its 5-slot schema, dumping and degrading instead of dropping the job."""
    try:
        letter, style_warnings = await tailor_cover_letter(candidate, job, report, llm=llm)
    except Exception as exc:
        message = f"Cover letter skipped: {exc}"
        dump_rejected_cover_letter(output_dir, errors=[message], draft={"error": str(exc)})
        return None, [message]

    factual_errors = letter.validate_factual(candidate)
    if factual_errors:
        dump_rejected_cover_letter(output_dir, errors=factual_errors, draft=letter.model_dump())
        return None, [f"Cover letter skipped: {factual_errors[0]}"]

    return letter, [f"Cover letter: {warning}" for warning in style_warnings]


async def tailor_application_package(
    candidate: Candidate,
    job: Job,
    report: MatchReport,
    *,
    llm: LLMClient,
    renderer: ApplicationPackageRenderer,
    output_dir: Path,
) -> ApplicationPackage:
    """Tailor résumé content, draft the letter through its 5-slot schema, and render what passed audit."""
    ctx = build_tailoring_context(candidate, job, report)
    prompt = (
        f"{_TAILOR_DELTA_PREFIX}\n"
        f"<candidate_context>{ctx['candidate_context']}</candidate_context>\n"
        f"<candidate_interests>{ctx['interests']}</candidate_interests>\n"
        f"<job_context>{ctx['job_context']}</job_context>\n"
        f"<match_report>{ctx['match_json']}</match_report>"
    )
    delta = await llm.invoke(prompt, TailoringDelta, model_env="MODEL_WRITER", num_predict=2048)
    delta = _normalize_tailoring_delta(delta, candidate, report.matched_skills)
    repair_used = False

    _, blocking_errors, style_warnings = _inspect_tailoring_delta(delta, candidate, job)
    if blocking_errors or len(style_warnings) >= 2:
        repair_used = True
        repair_prompt = REPAIR_DOCUMENT_PROMPT.format(
            errors="\n".join(f"- {err}" for err in (*blocking_errors, *style_warnings)),
            candidate_context=ctx["candidate_context"],
            interests=ctx["interests"],
            job_context=ctx["job_context"],
            previous_json=delta.model_dump_json(),
        )
        delta = await llm.invoke(repair_prompt, TailoringDelta, model_env="MODEL_WRITER", num_predict=2048)
        delta = _normalize_tailoring_delta(delta, candidate, report.matched_skills)
        _, remaining_blocking, _ = _inspect_tailoring_delta(delta, candidate, job)
        if remaining_blocking:
            raise ValueError(f"TailoringDelta failed audit checks after repair: {remaining_blocking}")

    letter, letter_warnings = await _draft_cover_letter(
        candidate, job, report, llm=llm, output_dir=output_dir
    )
    package = renderer.render_package(
        candidate=candidate,
        job=job,
        delta=delta,
        output_dir=output_dir,
        letter=letter,
        warnings=letter_warnings,
    )
    if not package.quality.hard_floors_passed:
        if repair_used:
            raise QualityFloorError(_first_failing_hard_key(package))
        repair_prompt = REPAIR_QUALITY_PROMPT.format(
            hints="\n".join(f"- {hint}" for hint in package.quality.repair_hints),
            candidate_context=ctx["candidate_context"],
            interests=ctx["interests"],
            job_context=ctx["job_context"],
            previous_json=delta.model_dump_json(),
        )
        delta = await llm.invoke(repair_prompt, TailoringDelta, model_env="MODEL_WRITER", num_predict=1024)
        delta = _normalize_tailoring_delta(delta, candidate, report.matched_skills)
        _, remaining_blocking, _ = _inspect_tailoring_delta(delta, candidate, job)
        if remaining_blocking:
            raise QualityFloorError("truthfulness")
        package = renderer.render_package(
            candidate=candidate,
            job=job,
            delta=delta,
            output_dir=output_dir,
            letter=letter,
            warnings=letter_warnings,
        )
        if not package.quality.hard_floors_passed:
            raise QualityFloorError(_first_failing_hard_key(package))
    soft_hints = [hint for hint in package.quality.repair_hints if "(soft)" in hint]
    if soft_hints:
        package = package.model_copy(update={"warnings": [*package.warnings, *soft_hints]})
    return package
