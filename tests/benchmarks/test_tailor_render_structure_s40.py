"""Stage 40 S40-04: render-structure checks for skill aliases, project stars, dangling dots, and section presence."""

from __future__ import annotations

import json
from pathlib import Path

from job_automation.benchmarks.tailor import CASES_ROOT, _render_structure_ok, run_benchmark, summarize

_S40_CASES = {
    "s40-year-only-dates",
    "s40-yyyy-mm-dates",
    "s40-long-brief-four-roles",
    "s40-letter-200-pass",
    "s40-letter-165-flag",
    "s40-hybrid-unconfirmed",
    "s40-azure-alias",
    "s40-project-stars",
    "s40-header-dangling-dot",
    "s40-education-certifications",
}

_SKILLS_DUP = "## Skills\nCloud & DevOps: Azure, Microsoft Azure, Docker\nOther: Foo Tool\n"
_SKILLS_OK = "## Skills\nCloud & DevOps: Azure, Docker\nOther: Foo Tool\n"
_PROJECTS_STARS = "## Projects\n**** X**\n"
_PROJECTS_OK = "## Projects\n**X — Tool for reports**\n"
_DANGLING = "Mina Example · Toronto ·\nmina@example.test\n"
_CLEAN_HEADER = "Mina Example · Toronto\nmina@example.test\n"
_NO_EDU = "## Skills\nOther: Foo Tool\n"
_EDU = "## Education\nBSc\n"


def test_skill_alias_duplicates_fail_the_check() -> None:
    assert not _render_structure_ok(_SKILLS_DUP, {"no_alias_dupes": True})
    assert _render_structure_ok(_SKILLS_OK, {"no_alias_dupes": True})


def test_raw_stars_on_project_lines_fail_the_check() -> None:
    assert not _render_structure_ok(_PROJECTS_STARS, {"no_raw_project_stars": True})
    assert _render_structure_ok(_PROJECTS_OK, {"no_raw_project_stars": True})


def test_dangling_middot_fails_the_check() -> None:
    assert not _render_structure_ok(_DANGLING, {"no_dangling_dot": True})
    assert _render_structure_ok(_CLEAN_HEADER, {"no_dangling_dot": True})


def test_required_sections_fail_when_missing() -> None:
    assert not _render_structure_ok(_NO_EDU, {"sections": ["## Education"]})
    assert _render_structure_ok(_NO_EDU + _EDU, {"sections": ["## Education"]})


def test_render_structure_benchmark() -> None:
    """S40-04: every render-structure case passes offline, with the S40 cases present in held-out."""
    held = json.loads((CASES_ROOT / "held-out" / "cases-v1.json").read_text(encoding="utf-8"))
    present = {c["case_id"] for c in held["cases"]}
    assert _S40_CASES <= present
    results = run_benchmark("held-out")
    metrics = summarize(results)
    assert metrics["render_structure"] == 1.0
    assert metrics["unsupported_claim_rate"] == 0.0
    assert Path(CASES_ROOT).is_dir()
