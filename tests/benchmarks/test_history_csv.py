from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.benchmarks.runner import HISTORY_COLUMNS, HistoryError, append_history_rows

HEADER = ",".join(HISTORY_COLUMNS) + "\n"
ROW = ("02-match", "job-model-extract-v6", 0.8132, 1.08, "0.08", 6.73, True)
ROW_LINE = "2026-12-12,t-1,bbbbbbb,02-match,job-model-extract-v6,0.8132,1.08,0.08,6.73,True"


def test_history_appends_one_row_per_suite(tmp_path: Path) -> None:
    """S24-04: existing bytes stay as a prefix and exactly one line is added."""
    path = tmp_path / "history.csv"
    old = HEADER + "2026-12-01,baseline,aaaaaaa,02-match,job-model-extract-v6,0.8132,1.08,0.08,6.73,True\n"
    path.write_text(old, encoding="utf-8")

    written = append_history_rows([ROW], ticket="t-1", commit="bbbbbbb", date="2026-12-12", path=path)

    new = path.read_bytes()
    old_bytes = old.encode("utf-8")
    assert written == 1
    assert new.startswith(old_bytes)
    assert new[len(old_bytes):].decode("utf-8").splitlines() == [ROW_LINE]


def test_history_new_file_gets_header_once(tmp_path: Path) -> None:
    """S24-04: a missing file gets one header; later appends add rows only; empty det_share stays empty."""
    path = tmp_path / "history.csv"
    other = ("05-resolve", "recommend-v1", 1.0, 1.0, "n/a", 2.5, False)

    append_history_rows([ROW], ticket="t-1", commit="bbbbbbb", date="2026-12-12", path=path)
    append_history_rows([other], ticket="t-2", commit="ccccccc", date="2026-12-12", path=path)

    assert path.read_text(encoding="utf-8").splitlines() == [
        HEADER.rstrip("\n"),
        ROW_LINE,
        "2026-12-12,t-2,ccccccc,05-resolve,recommend-v1,1.0,1.0,,2.5,False",
    ]


def test_history_foreign_header_refused(tmp_path: Path) -> None:
    """S24-04: a file with another header fails closed and its bytes stay unchanged."""
    path = tmp_path / "history.csv"
    raw = b"date,suite,accuracy\n2026-12-01,02-match,0.8\n"
    path.write_bytes(raw)

    with pytest.raises(HistoryError):
        append_history_rows([ROW], ticket="t-1", commit="bbbbbbb", date="2026-12-12", path=path)

    assert path.read_bytes() == raw


# --- S9: ticket resolution, multi-suite CLI, merge with latest ------------------------------------------------

import argparse  # noqa: E402
import csv  # noqa: E402
import json  # noqa: E402
from typing import Any  # noqa: E402

from job_automation.benchmarks import runner  # noqa: E402
from job_automation.benchmarks.runner import STAGES, TicketError, merge_with_latest, resolve_ticket  # noqa: E402


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A tmp benchmarks dir with stubbed suites: no suite code, git or chart rendering runs."""
    (tmp_path / "benchmarks").mkdir()
    ran: list[str] = []

    def fake_run(stage: str, args: argparse.Namespace, settings: Any = None) -> Any:
        ran.append(stage)
        _m, _p, acc, calls, det, _g, _l = STAGES[stage]
        held = {acc: 0.5, calls: 1.0, "p50_ms": 2.0}
        if det is not None:
            held[det] = 0.25
        return {"held-out": held}, True, {}

    monkeypatch.setattr(runner, "_ROOT", tmp_path)
    monkeypatch.setattr(runner, "_run", fake_run)
    monkeypatch.setattr(runner, "_provenance", lambda: ("c" * 40, False))
    monkeypatch.setattr(runner, "_write_results", lambda stage, payload: None)
    monkeypatch.setattr(runner, "_render_charts", lambda args: 0)
    monkeypatch.setattr(runner, "_current_branch", lambda: "main")
    monkeypatch.ran = ran  # type: ignore[attr-defined]
    return tmp_path / "benchmarks"


def _bench(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    runner.add_arguments(parser)
    return runner.run_benchmarks(parser.parse_args(argv))


def _history(bench_dir: Path) -> list[dict[str, str]]:
    path = bench_dir / "history.csv"
    return list(csv.DictReader(path.open(encoding="utf-8"))) if path.exists() else []


def test_history_all_appends_seven(bench: Path) -> None:
    """S24-04: `bench all --update-docs --ticket t-1` appends one row per suite."""
    _bench(["all", "--update-docs", "--ticket", "t-1"])
    rows = _history(bench)
    assert [r["suite"] for r in rows] == list(STAGES)
    assert {r["ticket"] for r in rows} == {"t-1"}


def test_history_two_named_suites(bench: Path) -> None:
    """S24-04: named suites append in given order; metrics_latest.csv keeps all suites."""
    _bench(["all", "--update-docs", "--ticket", "t-0"])
    before = len(_history(bench))
    _bench(["02-match", "16-extraction", "--update-docs", "--ticket", "t-1"])
    rows = _history(bench)[before:]
    assert [r["suite"] for r in rows] == ["02-match", "16-extraction"]
    latest = list(csv.DictReader((bench / "metrics_latest.csv").open(encoding="utf-8")))
    assert [r["stage"] for r in latest] == list(STAGES)


def test_history_ticket_defaults_to_branch(bench: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S24-04: without --ticket the stage-* branch name is the ticket."""
    monkeypatch.setattr(runner, "_current_branch", lambda: "stage-99-demo")
    _bench(["02-match", "--update-docs"])
    assert [r["ticket"] for r in _history(bench)] == ["stage-99-demo"]


def test_history_non_stage_branch_updates_docs_without_history(bench: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Off a stage-* branch (e.g. main) without --ticket: README, CSV and charts refresh, no history row."""
    assert _bench(["all", "--update-docs"]) == 0
    assert monkeypatch.ran  # type: ignore[attr-defined]
    assert (bench / "README.md").is_file() and (bench / "metrics_latest.csv").is_file()
    assert not (bench / "history.csv").exists()


def test_history_invalid_explicit_ticket_still_exits_early(bench: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit but unsafe --ticket is still rejected before any suite runs."""
    with pytest.raises(SystemExit) as exc:
        _bench(["all", "--update-docs", "--ticket", "../x"])
    assert exc.value.code == 2
    assert monkeypatch.ran == []  # type: ignore[attr-defined]


@pytest.mark.parametrize("ticket", ["a,b", "", "Bad Id", "-x"])
def test_history_rejects_bad_ticket(bench: Path, monkeypatch: pytest.MonkeyPatch, ticket: str) -> None:
    """S24-04: an invalid ticket exits 2 and leaves history unchanged."""
    with pytest.raises(SystemExit) as exc:
        _bench(["02-match", "--update-docs", "--ticket", ticket])
    assert exc.value.code == 2
    assert monkeypatch.ran == []  # type: ignore[attr-defined]
    assert not (bench / "history.csv").exists()


@pytest.mark.parametrize("argv", [["nope"], ["all", "02-match"], ["charts", "02-match"]])
def test_history_unknown_suite_and_all_mix(bench: Path, argv: list[str]) -> None:
    """S24-04: unknown name or `all` mixed with names exits 2 and writes nothing."""
    with pytest.raises(SystemExit) as exc:
        _bench([*argv, "--update-docs", "--ticket", "t-1"])
    assert exc.value.code == 2
    assert not (bench / "history.csv").exists()


def test_history_live_run_not_appended(bench: Path) -> None:
    """S24-04 (D9): a --live run does not touch history.csv."""
    _bench(["02-match", "--live", "--update-docs", "--ticket", "t-1"])
    assert not (bench / "history.csv").exists()


def test_resolve_ticket_contract() -> None:
    assert resolve_ticket("t-1", branch_reader=lambda: "main") == "t-1"
    assert resolve_ticket(None, branch_reader=lambda: "stage-9-x") == "stage-9-x"
    with pytest.raises(TicketError):
        resolve_ticket(None, branch_reader=lambda: "main")


def test_merge_with_latest_replaces_same_stage(tmp_path: Path) -> None:
    latest = tmp_path / "metrics_latest.csv"
    latest.write_text(
        "stage,prompt_version,accuracy,calls_per_item,det_share,p50_ms,passed\n"
        "02-match,v1,0.5,1.0,0.1,1.0,True\n05-resolve,r1,1.0,1.0,,1.0,True\n",
        encoding="utf-8",
    )
    fresh = ("05-resolve", "r2", 0.9, 2.0, "n/a", 3.0, False)
    merged = merge_with_latest([fresh], latest)
    assert [r[0] for r in merged] == ["02-match", "05-resolve"]
    assert merged[1] == fresh
    assert merge_with_latest([fresh], tmp_path / "missing.csv") == [fresh]


def _seed_results(bench_dir: Path) -> None:
    """A results.json per suite, as a previous full run would have written them."""
    for stage in STAGES:
        path = bench_dir / stage / "results.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        totals = {"accuracy": 1.0, "calls_per_item": 1.0, "determinism_share": None, "p50_ms": 2.0, "gate_passed": True}
        doc = {"suite": stage, "prompt_version": f"{stage}-p", "totals": totals}
        path.write_text(json.dumps(doc), encoding="utf-8")


def _snapshot_stages(bench_dir: Path) -> list[str]:
    text = (bench_dir / "README.md").read_text(encoding="utf-8")
    snapshot = text.split("## Latest Snapshot", 1)[1].split("## Prompt Revision History", 1)[0]
    return [line.split("`")[1] for line in snapshot.splitlines() if line.startswith("| `")]


def test_single_suite_run_keeps_all_seven_readme_rows(bench: Path) -> None:
    """F1 (D8): a one-suite --update-docs run and `bench charts` keep the other six README rows from results.json."""
    _seed_results(bench)
    _bench(["16-extraction", "--update-docs", "--ticket", "t-1"])
    assert _snapshot_stages(bench) == list(STAGES)
    _bench(["charts"])
    assert _snapshot_stages(bench) == list(STAGES)


def test_readme_history_section_points_to_history_csv(bench: Path) -> None:
    """S24-04: the README history section points at history.csv."""
    _bench(["02-match", "--update-docs", "--ticket", "t-1"])
    assert "history.csv" in (bench / "README.md").read_text(encoding="utf-8").split("## Prompt Revision History")[1]


# --- S10: seeded baseline rows --------------------------------------------------------------------------------

BASELINE_HISTORY = Path(__file__).resolve().parents[2] / "benchmarks" / "history.csv"
BASELINE_PINNED = [
    ("02-match", "job-model-extract-v6", 0.8132, 1.08, "0.08", 6.73),
    ("03-tailor", "tailoring-draft-v3", 1.0, 1.0, "0.1818", 9.33),
    ("04-forms", "form-answers-v2", 1.0, 0.1053, "0.8947", 0.12),
    ("05-resolve", "recommend-v1", 1.0, 0.3333, "", 1.78),
    ("07-run", "form-answers-v2", 1.0, 2.3636, "0.1818", 14.48),
    ("11-pipeline", "job-model-extract-v6", 1.0, 0.9048, "0.381", 0.82),
    ("16-extraction", "job-model-extract-v6", 1.0, 1.0125, "", 0.41),
]


def test_history_baseline_rows() -> None:
    """S24-05: the first 7 rows are the base-commit baseline, one per suite, with pinned values."""
    with BASELINE_HISTORY.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))[:7]
    assert [r["ticket"] for r in rows] == ["baseline"] * 7
    assert len({r["suite"] for r in rows}) == 7
    assert all(r["passed"] == "True" for r in rows)
    for row, (suite, version, acc, calls, det, p50) in zip(rows, BASELINE_PINNED, strict=True):
        assert row["suite"] == suite
        assert row["prompt_versions"] == version
        assert float(row["accuracy"]) == acc
        assert float(row["calls_per_item"]) == calls
        assert row["det_share"] == det
        assert float(row["p50_ms"]) == p50


# --- r5 fix-back: short commit sha, corrupt metrics_latest fallback ------------------------------------------


def test_history_commit_is_short_sha(bench: Path) -> None:
    """r5-1 (D20): the commit column holds the 7-char short sha, as the baseline rows do."""
    _bench(["02-match", "--update-docs", "--ticket", "t-1"])
    assert [r["commit"] for r in _history(bench)] == ["c" * 7]


FULL_HEADER = "stage,prompt_version,accuracy,calls_per_item,det_share,p50_ms,passed\n"


@pytest.mark.parametrize(
    "corrupt",
    ["stage,prompt_version\n02-match,v1\n", FULL_HEADER + "02-match,v1,abc,1.0,,1.0,True\n"],
    ids=["missing-columns", "non-numeric"],
)
def test_corrupt_latest_falls_back_to_fresh_rows(
    bench: Path, corrupt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """r5-3 (design: metrics_latest merge): unreadable latest file warns, falls back to fresh rows, keeps history."""
    (bench / "metrics_latest.csv").write_text(corrupt, encoding="utf-8")
    _bench(["02-match", "--update-docs", "--ticket", "t-1"])
    assert [r["suite"] for r in _history(bench)] == ["02-match"]
    latest = list(csv.DictReader((bench / "metrics_latest.csv").open(encoding="utf-8")))
    assert [r["stage"] for r in latest] == ["02-match"]
    assert "warning" in capsys.readouterr().err.lower()
