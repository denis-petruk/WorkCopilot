"""Stage 25 F4: the render-structure spec's ``groups`` type matches the case data (skill -> group string)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import get_type_hints

from job_automation.benchmarks.tailor import RenderStructureSpec, _render_structure_ok


def test_groups_spec_type_is_skill_to_group_string() -> None:
    hints = get_type_hints(RenderStructureSpec)
    assert hints["groups"] == dict[str, str]


def test_groups_string_form_checks_expected_group_line() -> None:
    text = "## Skills\nDatabases: SQL Server, Power BI\nOther: Foo Tool\n"
    assert _render_structure_ok(text, {"groups": {"SQL Server": "Databases"}})
    assert not _render_structure_ok(text, {"groups": {"SQL Server": "Other"}})


_GOOD = (
    "## Skills\nLanguages: Python\nDatabases: SQL Server, Power BI\nTesting: xUnit\nOther: Foo Tool\n"
    "\n## Education\nBSc\n\n## Languages\nEnglish (native) · French (intermediate)\n"
    "\n## Certifications\nAZ-900 — Microsoft, 2024: Cloud basics\n"
)


def test_render_structure_ok_true_for_matching_text() -> None:
    spec: RenderStructureSpec = {
        "groups": {"SQL Server": "Databases", "xUnit": "Testing"},
        "not_in_other": ["SQL Server", "xUnit"],
        "other_last": True,
        "cert_lines": ["AZ-900 — Microsoft, 2024: Cloud basics"],
        "languages_line": "English (native) · French (intermediate)",
        "absent": ["Co-op work term"],
        "contains": ["BSc"],
    }
    assert _render_structure_ok(_GOOD, spec)


def test_render_structure_ok_false_when_other_not_last_or_absent_present() -> None:
    other_first = "## Skills\nOther: Foo Tool\nDatabases: SQL Server\n"
    assert not _render_structure_ok(other_first, {"other_last": True})
    assert not _render_structure_ok(_GOOD, {"not_in_other": ["Foo Tool"]})
    assert not _render_structure_ok(_GOOD, {"absent": ["Cloud basics"]})


def test_render_structure_ok_false_for_missing_cert_language_or_contains() -> None:
    assert not _render_structure_ok(_GOOD, {"cert_lines": ["AZ-900 — Microsoft, 2024:\n"]})
    assert not _render_structure_ok(_GOOD, {"languages_line": "English (native)"})
    assert not _render_structure_ok(_GOOD, {"contains": ["Warsaw, Poland"]})


def test_render_structure_groups_fail_without_skills_section() -> None:
    assert not _render_structure_ok("## Education\nBSc\n", {"groups": {"SQL Server": "Databases"}})
    assert _render_structure_ok("## Education\nBSc\n", {})


def test_held_out_has_render_structure_cases() -> None:
    path = Path(__file__).resolve().parents[2] / "benchmarks/03-tailor/held-out/cases-v1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    assert sum(1 for c in cases if c.get("render_structure")) >= 5
