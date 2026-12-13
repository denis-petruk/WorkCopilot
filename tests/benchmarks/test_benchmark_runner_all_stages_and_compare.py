"""S06-01/S06-02: one offline runner for every stage and a held-out keep/reject rule."""

import json
from pathlib import Path

import pytest

from job_automation.entrypoints import app


def test_all_prints_one_passing_row_per_stage(capsys: pytest.CaptureFixture[str]) -> None:
    assert app.main(["bench", "all"]) == 0
    rows = capsys.readouterr().out.splitlines()[1:]
    assert [r.split()[0] for r in rows] == [
        "02-match", "03-tailor", "04-forms", "05-resolve", "07-run", "11-pipeline", "16-extraction"
    ]
    assert all(r.endswith("PASS") for r in rows)


def test_compare_keeps_only_a_candidate_that_is_not_worse(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def save(name: str, accuracy: float, calls: float) -> Path:
        doc = {"dataset": "03-tailor-v1", "prompt_version": name,
               "held_out": {"evidence_coverage": accuracy, "calls_per_posting": calls}}  # fmt: skip
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    base = save("current", 0.9, 1.0)
    app.main(["bench", "--compare", str(base), str(save("better", 0.95, 1.0))])
    app.main(["bench", "--compare", str(base), str(save("costlier", 0.95, 2.0))])
    assert capsys.readouterr().out.count("KEEP candidate") == 1
