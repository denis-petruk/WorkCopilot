"""Stage 03 tailoring benchmark: recorded fake writer responses through the real tailoring and review path.

Run: ``python -m job_automation bench <stage>``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import statistics
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, TypedDict

from job_automation.benchmarks.match import Recorded, mean
from job_automation.candidate.domain.models import Candidate
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.jobs.domain.models import (
    Job,
    JobAlias,
    JobDescription,
    JobLocation,
    JobPostingFacts,
    JobRequirements,
    JobRequirementsSnapshot,
    JobSourceKey,
    NonSkillRequirement,
    PostingAsks,
)
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.skills.domain.resolver import skill_kin
from job_automation.skills.domain.seed import build_seed_catalog
from job_automation.tailoring.application.service import Decision, TailoringService
from job_automation.tailoring.domain.documents import (
    HARD_FLAGS,
    LETTER_WORDS,
    DocumentPair,
    canonical_skill_alias,
    check,
    hard_flags,
)

CASES_ROOT = Path(__file__).resolve().parents[3] / "benchmarks" / "03-tailor"
SPLITS = ("tuning", "held-out")
_DROPPED = {"unsupported_number", "unsupported_tech", "status_mismatch"}
_UNSUPPORTED = {"unsupported_number", "unsupported_employer", "unsupported_tech", "status_mismatch"}
_TODAY = date(2026, 12, 12)

_BRIEF_CAP = 9_000
_DATES = re.compile(
    r"\((?:(?:[A-Z][a-z]{2} )?\d{4})(?: – (?:(?:[A-Z][a-z]{2} )?\d{4}|Present))?\)"
)  # "(Mar 2025 – Present)", "(2025)", "(2021 – 2022)"
_ORDER = ("## Summary", "## Skills", "## Experience", "## Projects", "## Certifications", "## Education")

_Recorded = Recorded  # the 03-tailor live stub name (the runner replaces it for `--live`)


@dataclass
class CaseResult:
    case_id: str
    calls: int
    calls_ok: bool
    handoff_ok: bool
    untouched_ok: bool
    invented: bool
    flagged: bool
    coverage: float | None
    elapsed_ms: float
    prompts: tuple[str, ...]
    render_ok: bool = True
    after_drop: bool = False
    bullets_valid: float = 1.0
    letter_ok: bool | None = None
    render_structure_ok: bool | None = None
    brief_recall: float | None = None
    bullets_kept: float | None = None
    hard_flags: tuple[str, ...] = ()
    expect_hard_flags: tuple[str, ...] = ()
    gate_outcome: str | None = None
    gate_ok: bool = True


class _FeedbackTap:
    """Delegates to the real writer port and records the gate feedback sent with each revision."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.feedback: list[str] = []

    async def draft(self, *args: Any, **kwargs: Any) -> Any:
        return await self.inner.draft(*args, **kwargs)

    async def revise(self, request: Any, kind: Any, text: str, feedback: str, **kwargs: Any) -> Any:
        self.feedback.append(feedback)
        return await self.inner.revise(request, kind, text, feedback, **kwargs)


class RenderStructureSpec(TypedDict, total=False):
    groups: dict[str, str]  # skill -> expected group line
    not_in_other: list[str]
    other_last: bool
    cert_lines: list[str]
    languages_line: str
    absent: list[str]
    contains: list[str]
    sections: list[str]  # headings that must be present
    no_alias_dupes: bool  # each canonical skill (after alias mapping) printed once
    no_raw_project_stars: bool  # a Projects line carries at most one ** pair
    no_dangling_dot: bool  # no line ends with a dangling middle dot


def _render_structure_ok(text: str, spec: RenderStructureSpec) -> bool:
    """Deterministic structure checks on the final résumé text (stage 25)."""
    skills = text.split("## Skills", 1)[-1].split("\n## ", 1)[0].splitlines() if "## Skills" in text else []
    lines = [x.strip() for x in skills if ":" in x]
    by_group = {x.split(":", 1)[0]: [t.strip() for t in x.split(":", 1)[1].split(",")] for x in lines}
    if spec.get("no_alias_dupes"):
        names = [canonical_skill_alias(t) for group in by_group.values() for t in group]
        if len(names) != len(set(names)):
            return False
    if spec.get("no_raw_project_stars"):
        projects = text.split("## Projects", 1)[-1].split("\n## ", 1)[0].splitlines() if "## Projects" in text else []
        if any(line.count("**") > 2 for line in projects):
            return False
    if spec.get("no_dangling_dot") and any(line.rstrip().endswith("·") for line in text.splitlines()):
        return False
    if any(h not in text.splitlines() for h in spec.get("sections", [])):
        return False
    for skill, expected in spec.get("groups", {}).items():
        if skill not in by_group.get(expected, []):
            return False
    other = by_group.get("Other", [])
    if any(s in other for s in spec.get("not_in_other", [])):
        return False
    if spec.get("other_last") and lines and "Other" in by_group and not lines[-1].startswith("Other:"):
        return False
    if any(c not in text for c in spec.get("cert_lines", [])):
        return False
    wanted = spec.get("languages_line")
    if wanted is not None:
        after = text.split("## Languages\n", 1)
        if len(after) < 2 or after[1].split("\n", 1)[0].strip() != wanted:
            return False
    if any(a in text for a in spec.get("absent", [])):
        return False
    return all(c in text for c in spec.get("contains", []))


def _render_ok(case: dict[str, Any], resume: str, draft: str) -> bool:
    """Deterministic checks on the composed résumé and the draft request (stage 19 evidence)."""
    spec = case.get("render")
    if not spec:
        return True
    skills = resume.split("## Skills", 1)[-1].split("## Experience", 1)[0]
    heads = [resume.index(h) for h in _ORDER if h in resume]
    experience = resume.split("## Experience", 1)[-1].split("\n## ", 1)[0] if "## Experience" in resume else ""
    entries = [line for line in experience.splitlines() if line.startswith("**")]
    user = re.sub(r"</?\w+>\n?", "", draft)
    ids = re.findall(r"^F(\d+):", user, flags=re.M)
    certs = resume.split("## Certifications\n", 1)[-1].split("\n\n", 1)[0].splitlines() if "## Cert" in resume else []
    links = [link["url"] for link in case["candidate"].get("links", [])]
    projects = case["candidate"].get("projects", [])
    taglines = [f"**{p['name']} — {p['description']}**" for p in projects if p.get("description")]
    return (
        bool(user)
        and all(t in resume for t in spec["contains"])
        and all(url in resume for url in links)
        and all(line in resume for line in taglines)
        and not any(t in skills for t in spec["absent"])
        and heads == sorted(heads)
        and bool(entries)
        and len(_DATES.findall(experience)) == len(entries)
        and all(_DATES.search(entry) for entry in entries)
        and len(certs) <= 3
        and len(user) <= _BRIEF_CAP
        and len(ids) == len(set(ids))
    )


def build_candidate(data: dict[str, Any]) -> Candidate:
    return Candidate.model_validate_json(json.dumps(data))


def build_job(job_id: str, spec: dict[str, Any]) -> Job:
    """A stored-shape ``Job`` with cached requirements built from plain term lists."""
    source = JobSourceKey(provider="indeed", provider_job_id=job_id)
    text = spec["description"]
    terms = [
        {"kind": "skill", "name": name, "minimum_years": None, "evidence": {"quote": name}} for name in spec["terms"]
    ]
    group = {"importance": "required", "operator": "all_of", "terms": terms, "evidence": {"quote": spec["terms"][0]}}
    requirements = JobRequirements.model_validate_json(
        json.dumps(
            {"schema_version": 1, "coverage": "requirements_found", "administrative": [], "professional": [group],
             "experience": []}
        )
    )  # fmt: skip
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    asks = PostingAsks(
        requirement_lines=tuple(spec.get("requirement_lines", ())),
        duties=tuple(spec.get("duties", ())),
        non_skill=tuple(NonSkillRequirement(**n) for n in spec.get("non_skill", ())),
        degree=spec.get("degree"),
        min_years=spec.get("min_years"),
    )
    return Job(
        schema_version=1, job_id=job_id, revision=1, canonical_source=source,
        aliases=(JobAlias(source=source, url=f"https://www.indeed.com/viewjob?jk={job_id}"),),
        posting=JobPostingFacts(
            title=spec["title"], company=spec["company"], remote_country_codes=(),
            location=JobLocation(country_code="CA", region="Ontario", city="Toronto"),
            work_mode=spec.get("work_mode", "onsite"),
        ),
        asks=asks,
        description=JobDescription(source=source, text=text, sha256=digest, sanitizer_version=1),
        requirements=JobRequirementsSnapshot(
            source=source, description_sha256=digest, sanitizer_version=1, prompt_version="bench",
            model_contract="bench", requirements=requirements,
        ),
    )  # fmt: skip


async def _run_case(case: dict[str, Any]) -> CaseResult:
    expected = case["expected"]
    candidate = build_candidate(case["candidate"])
    job = build_job(case["case_id"], case["job"])
    script = [Decision(**step) for step in case.get("review", ())]
    seen: list[DocumentPair] = []
    review_calls = 0
    handed: list[DocumentPair] = []

    async def review(pair: DocumentPair) -> Decision:
        nonlocal review_calls
        review_calls += 1
        seen.append(pair)
        return script.pop(0)

    catalog = build_seed_catalog()
    with tempfile.TemporaryDirectory() as folder:
        repository = FileDocumentRepository(Path(folder).resolve() / "data")
        repository.set_document_review(not case.get("review_off", False))
        counting = CountingLLMPort(_Recorded(case["responses"]), record_requests=True)
        service = TailoringService(
            port=LLMTailoringWriter(counting), repository=repository, candidate=lambda: candidate,
            today=lambda: _TODAY, term_kin=lambda names: skill_kin(catalog, names),
        )
        started = time.perf_counter()
        expect_gate = expected.get("expect_gate")
        raised: set[str] = set()
        gate_outcome: str | None = None
        final: DocumentPair | None
        if expect_gate:
            tap = _FeedbackTap(service.port)
            service.port = tap  # type: ignore[assignment]
            gated = await service.gated(job)
            gate_outcome = gated.outcome
            final = gated.pair
            raised = set(gated.hard) | {
                line.split(":", 1)[0] for fb in tap.feedback for line in fb.splitlines()
            } & HARD_FLAGS
        else:
            outcomes = await service.deliver([(job, case["route"])], review, handed.append)
            final = outcomes[0].pair if outcomes else None
            raised = set(hard_flags(final.resume.flags + final.letter.flags)) if final else set()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
    request, _ = service._input(job)
    grounding = request.grounding
    ids = set(request.brief.fact_ids) if request.brief else set()
    valid = {f.text for f in request.brief.items} if request.brief else set()
    valid |= {b["text"] for r in case["responses"] for p in r.get("resume", {}).get("positions", ())
              for b in p["bullets"] if b["fact_id"] in ids}  # fmt: skip
    lines = [x[2:] for x in final.resume.text.split("## Experience", 1)[-1].split("\n## ", 1)[0].splitlines()
             if x.startswith("- ")] if final else []  # fmt: skip
    leaked = False
    if final and grounding:
        leaked = any(
            set(check(t, kind="bullet", grounding=grounding)) & _DROPPED for t in (final.letter.text, *lines)
        )
    invented = expected["unsupported"]
    words = len(final.letter.text.split()) if final else 0
    untouched = True
    for step, (before, after) in enumerate(zip(seen, seen[1:], strict=False)):
        keep = "letter" if case["review"][step]["kind"] == "resume" else "resume"
        untouched &= getattr(before, keep).text == getattr(after, keep).text
    flags = set(final.resume.flags + final.letter.flags) if final else set()
    held = {k.name.casefold() for k in candidate.skills}
    wanted = {t.casefold() for t in case["job"]["terms"]} & held
    resume = final.resume.text.casefold() if final else ""
    prompts = tuple(m.content for r in counting.recorded_requests for m in r.messages)
    # The draft request is found by its response schema, not by its position in the request list.
    drafts = [r for r in counting.recorded_requests if r.schema_name == "_DraftDTO"]
    draft = next((m.content for r in drafts for m in r.messages if m.role == "user"), "")
    must_see = case.get("must_see", [])
    wanted_bullets = case.get("valid_bullets", [])
    return CaseResult(
        case_id=case["case_id"],
        brief_recall=(sum(m in draft for m in must_see) / len(must_see)) if must_see else None,
        bullets_kept=(sum(b in lines for b in wanted_bullets) / len(wanted_bullets)) if wanted_bullets else None,
        calls=counting.dispatched_calls,
        hard_flags=tuple(sorted(raised)),
        expect_hard_flags=tuple(sorted(expected.get("expect_hard_flags", ()))),
        gate_outcome=gate_outcome,
        gate_ok=gate_outcome == expect_gate if expect_gate else True,
        calls_ok=counting.dispatched_calls == expected["calls"] and review_calls == expected["reviews"],
        handoff_ok=len(handed) == expected["handed_off"],
        untouched_ok=untouched,
        invented=expected["unsupported"],
        flagged=bool(flags & _UNSUPPORTED),
        coverage=(sum(w in resume for w in wanted) / len(wanted)) if final and wanted else None,
        elapsed_ms=elapsed_ms,
        prompts=prompts,
        render_ok=_render_ok(case, final.resume.text if final else "", draft),
        after_drop=leaked,
        bullets_valid=(sum(t in valid for t in lines) / len(lines)) if lines else 1.0,
        letter_ok=(LETTER_WORDS[0] <= words <= LETTER_WORDS[1]) if final and not invented else None,
        render_structure_ok=(
            _render_structure_ok(final.resume.text if final else "", case["render_structure"])
            if case.get("render_structure")
            else None
        ),
    )


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[CaseResult]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    return [asyncio.run(_run_case(case)) for case in data["cases"]]


def summarize(results: Sequence[CaseResult]) -> dict[str, float]:
    clean = [r for r in results if not r.invented and r.calls]
    invented = [r for r in results if r.invented]
    called = sum(1 for r in results if r.calls)
    return {
        "unsupported_claim_rate": mean([float(r.flagged) for r in clean]),
        "invented_detected": mean([float(r.flagged) for r in invented]),
        "evidence_coverage": mean([r.coverage for r in results if r.coverage is not None]),
        "calls_per_posting": round(sum(r.calls for r in results) / len(results), 4) if results else 0.0,
        "deterministic_share": round(sum(1 for r in results if r.calls == 0) / len(results), 4) if results else 0.0,
        "p50_ms": round(statistics.median([r.elapsed_ms for r in results]), 2) if results else 0.0,
        "calls_within_budget": mean([float(r.calls_ok and r.handoff_ok) for r in results]),
        "untouched_bytes": mean([float(r.untouched_ok) for r in results]),
        "render_checks": mean([float(r.render_ok) for r in results]),
        "render_structure": mean([float(r.render_structure_ok) for r in results if r.render_structure_ok is not None])
        if any(r.render_structure_ok is not None for r in results)
        else 1.0,
        "drafted": float(called),
        "unsupported_after_drop": mean([float(r.after_drop) for r in results if r.calls]),
        "bullets_fact_linked": mean([r.bullets_valid for r in results if r.calls]),
        "letter_in_range": mean([float(r.letter_ok) for r in results if r.letter_ok is not None]),
        "calls_per_item": round(sum(r.calls for r in results) / max(called, 1), 4),
        "brief_recall": _mean_present([r.brief_recall for r in results]),
        "bullets_kept": _mean_present([r.bullets_kept for r in results]),
        "hard_flag_recall": _hard_flag_recall(results),
        "false_hard_flag_rate": _false_hard_flag_rate(results),
        "max_calls_per_posting": float(max((r.calls for r in results), default=0)),
    }


def _hard_flag_recall(results: Sequence[CaseResult]) -> float:
    """Share of expected hard flags that were raised; 1.0 when none are expected."""
    wanted = [(r.case_id, f) for r in results for f in r.expect_hard_flags]
    hit = sum(1 for r in results for f in r.expect_hard_flags if f in r.hard_flags)
    return round(hit / len(wanted), 4) if wanted else 1.0


def _false_hard_flag_rate(results: Sequence[CaseResult]) -> float:
    """Share of cases that raised a hard flag the case does not expect."""
    bad = sum(1 for r in results if set(r.hard_flags) - set(r.expect_hard_flags))
    return round(bad / len(results), 4) if results else 0.0


def _mean_present(values: Sequence[float | None]) -> float:
    present = [v for v in values if v is not None]
    return mean(present) if present else 1.0


_ROWS = (
    ("unsupported-claim rate", "unsupported_claim_rate"),
    ("invented claims caught", "invented_detected"),
    ("evidence coverage", "evidence_coverage"),
    ("calls/posting", "calls_per_posting"),
    ("deterministic share", "deterministic_share"),
    ("p50 ms", "p50_ms"),
    ("calls+handoff in budget", "calls_within_budget"),
    ("untouched doc bytes", "untouched_bytes"),
    ("render checks", "render_checks"),
    ("render structure", "render_structure"),
)
