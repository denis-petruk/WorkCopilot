# Phase 1 — Baseline repair, manifest and migration safety

**Status:** IMPLEMENTED (2026-11-30); Gates 1–3 PASS, Gates 4–5 BLOCKED — independent reviewers unavailable. **Depends on:** none. **Owner:** phase coder (fresh context); gates 4–5 independent reviewers.
**Approved design:** `../architecture.md` §4.4, §12, §13 phase 1, §15.2 item 5.
**Plan decisions:** PD-04, PD-05, PD-08.

## Goal and approved decisions

Make the recorded baseline green and make the repository installable and testable before any target behavior exists. Fix the 8 deterministic Python-3.12 annotation failures and the one flaky wall-clock assertion, resolve the unsatisfiable `mcp` pin, package the new namespace, and add the empty bridge allowlist plus the target architecture test that later phases extend.

## Exact paths

Create:

- `src/job_automation/__init__.py`
- `tests/test_architecture_target.py`
- `docs/features/architecture-migration/acceptance-receipt.md`
- `docs/features/architecture-migration/receipts/phase-01.md`

Modify:

- `tests/test_pipeline_misc.py`
- `tests/test_architecture_boundaries.py`
- `pyproject.toml`
- `.gitignore`
- `docs/project/acceptance-matrix.md` (phase column only; no decision text)

Delete: none.

Excluded: every other file under `src/`, `tests/`, `frontend/`, `docs/project/`, CI and runtime data. `.env` is never opened, printed or staged.

## Contracts and changes

1. **Annotation repair.** `tests/test_pipeline_misc.py` has no `from __future__ import annotations`; the moved preamble defines local fake classes whose annotations reference themselves (`-> _FakeLocator`, `Page`, `_FakeResp`, `_FakeListboxLocator`, `_FakeChipLocator`, `_FakeRadioOption`). Add `from __future__ import annotations` as the first statement after the module docstring. Do not change any test body or fixture.
2. **Timing repair.** In `tests/test_architecture_boundaries.py`, remove `import time` and the `assert time.perf_counter() - started < 0.15` line from `test_inward_only_imports_and_web_package_confinement`. Keep the AST scan and `assert violations == []`. Performance measurement belongs to D01.
3. **Manifest.** In `pyproject.toml`: change `mcp>=1.0.0,<2.0` to `mcp>=2.3.0,<3.0.0`; add `job_automation*` to `[tool.setuptools.packages.find].include`. No other dependency, version, script or tool configuration changes.
4. **Ignore rule.** Add `.venv-*/` to `.gitignore` so the clean-install check cannot leak an environment.
5. **Package marker.** `src/job_automation/__init__.py` contains only a docstring and `__version__ = "0.1.0"`. No imports, no side effects.
6. **Target architecture test.** `tests/test_architecture_target.py` defines `LEGACY_TO_TARGET_BRIDGES: dict[str, str] = {}` and four tests:
   - `test_target_package_does_not_import_legacy_modules` — AST-scans `src/job_automation/**/*.py`; no `domain`, `application`, `infrastructure`, `persistence`, `presentation` absolute imports.
   - `test_legacy_bridge_allowlist_is_empty` — every listed bridge module exists and is one-way; the dict is empty in this phase.
   - `test_declared_stack_matches_manifest` — verifies `fastapi`, `langgraph`, `pydantic` and `langchain-ollama` are declared; rejects `sqlalchemy`, `alembic`, `psycopg`, `supabase`, `firebase`, `auth0` in runtime dependencies and target imports. SQLite and the local model default are verified in phases 3 and 4.
   - `test_no_submit_capability_surface` — scans target code for submit/click-final/evaluate/shell names and submit-like routes; passes vacuously now and guards every later phase.
7. **Acceptance receipt.** Create the 49-row skeleton (`AC01`–`AC49`, decision ID, phase, `PENDING`) with the phase mapping from `readme.md` §2 and the phase files. No `PASS` is recorded in this phase.
8. **Matrix sync.** Update only the `Phase (proposed)` column in `docs/project/acceptance-matrix.md` to the plan's phase numbers; leave the header note about proposal status and all behavior text intact.

## Steps

1. Apply the two test repairs and re-run the full suite; record that the 8 `NameError`s are gone and the timing test is stable.
2. Apply the manifest and ignore changes.
3. Create the target package marker.
4. Create `tests/test_architecture_target.py`.
5. Create the acceptance receipt and phase receipt skeleton, then update the matrix phase column.
6. Validate a clean install in a throwaway environment.

## Tests and acceptance

- The repaired suite must pass with no deselected test beyond the existing 4 browser deselections.
- `tests/test_pipeline_misc.py` behavior is unchanged; only annotation evaluation changes.
- The timing test must pass on three consecutive runs to demonstrate stability, without asserting a wall-clock bound.
- `tests/test_architecture_target.py` must fail if a target module imports a legacy package or if a bridge entry is added without a removal phase.
- Clean install must succeed with `fastmcp 4.2.6` and `mcp 2.3.x`; importing `mcp.client.stdio` must work because the mail clients import it.

## Rollback

Restore the five modified files and delete the four created paths. No runtime state exists; no database, artifact or legacy file is touched.

## Quality gates

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
```

Clean-install evidence:

```bash
uv venv --python 3.12 .venv-clean
uv pip install --python .venv-clean/bin/python -e '.[dev,browser,test]'
.venv-clean/bin/python -c "import job_automation, fastmcp, mcp; print(job_automation.__version__, fastmcp.__version__, mcp.__version__)"
rm -rf .venv-clean
```

Expected: pytest 392 passed, 0 failed, 4 deselected; compileall 0; Ruff 0; clean install 0. Report actual values.

Gates 4–5: independent reviewer confirms (a) no behavior or assertion weakening beyond the two recorded repairs, (b) the `mcp` change is the only resolution change, (c) no secret/runtime data was read, (d) `.env` and private roots remain untouched.

## Evidence and receipt

`receipts/phase-01.md` records: exact commands and exit codes, baseline before/after counts, the two repair diffs, the resolved dependency versions, the clean-install transcript, reviewer verdicts, and "Git unavailable". `acceptance-receipt.md` rows remain `PENDING` except AC48's phase-1 gate receipt.

## Decision and acceptance coverage

| Decision | Acceptance | Exact planned evidence | Expected |
|---|---|---|---|
| A01 | AC01 | `tests/test_architecture_target.py::test_declared_stack_matches_manifest` (no cloud/auth dependency) | PENDING (phase-1 stack slice) |
| A02 | AC02 | `tests/test_architecture_target.py::test_target_package_does_not_import_legacy_modules`, `::test_legacy_bridge_allowlist_is_empty` | PENDING (phase-1 guard slice) |
| A03 | AC03 | `tests/test_architecture_target.py::test_declared_stack_matches_manifest`; existing `tests/test_architecture_boundaries.py::test_single_zero_argument_entry_point` | PENDING (partial: stack and entry-point string) |
| A19 | AC43 | existing `tests/test_architecture_boundaries.py::test_single_zero_argument_entry_point`; no target composition yet | PENDING (baseline entry point only; composition root phase 8) |
| A23 | AC48 | all three commands plus independent reviews | PENDING or BLOCKED (gates 1–3 only) |

No case is `PASS` in phase 1: these rows record slice evidence only. AC43 is not observable until the phase-8 composition root, and AC01/AC03 retain runtime obligations in later phases.
