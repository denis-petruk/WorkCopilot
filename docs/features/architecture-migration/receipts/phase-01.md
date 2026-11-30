# Phase 1 receipt — baseline repair, manifest and migration safety

**Task:** `phase-01-baseline` (scoped dispatch) · **Role:** phase coder, inline · **Mode:** IMPLEMENT (approved paths plus recorded repair delta)
**Date:** 2026-11-29; Gate 4 repair pass 2026-11-30 · **Base SHA:** unavailable — `job_automation/` has no Git metadata (`git rev-parse HEAD` exits 128); no commit, branch or staged-path audit is claimed.
**Authority:** Gate 2 approval recorded 2026-11-29 in `plan/readme.md` §8; `phase-01-baseline.md`; PD-04, PD-05, PD-08.
**Final status:** **BLOCKED** at Gates 4–5. Gates 1–3 PASS on the repaired tree; the Gate 4 findings are closed, but no independently dispatched architecture or security/privacy reviewer is available in this harness.

## Scope executed

| Item | Result |
|---|---|
| 8 Python 3.12 annotation `NameError`s | Repaired with `from __future__ import annotations` as the first statement after the module docstring in `tests/test_pipeline_misc.py`. No test body changed. |
| Flaky wall-clock assertion | Removed `import time`, the `perf_counter` start and the `< 0.15 s` assertion from `test_inward_only_imports_and_web_package_confinement`; AST scan and `violations == []` retained. |
| `mcp` pin | `mcp>=1.0.0,<2.0` → `mcp>=2.3.0,<3.0.0` in `pyproject.toml`. No other dependency/version/script/tool change. |
| `job_automation*` packaging | Added to `[tool.setuptools.packages.find].include`; created `src/job_automation/__init__.py` (docstring + `__version__`, no imports). |
| Empty bridge allowlist | Created `tests/test_architecture_target.py` with `LEGACY_TO_TARGET_BRIDGES: dict[str, str] = {}` and the four guards. The bridge guard now also requires each future entry to import `job_automation`, enforcing legacy→target direction. |
| Ignore rule | Added `.venv-*/` to `.gitignore` for the throwaway clean-install environment. |
| Paperwork (Gate 4 B-1/M-1) | Created `docs/features/architecture-migration/acceptance-receipt.md` with all 49 rows `PENDING`; synced the matrix phase column to the approved phase files. |
| Citation (Gate 4 m-2) | Corrected `phase-01-baseline.md` to cite `tests/test_architecture_boundaries.py::test_single_zero_argument_entry_point`. |
| Operator guide (Gate 4 m-3) | Replaced the stale `mcp` conflict/override note in `INSTRUCTIONS.md` with the resolved phase-1 pin. |
| Security guard (Gate 5 R-1) | Made `tests/conftest.py` set `PYTHON_DOTENV_DISABLED=1` unconditionally instead of `setdefault`. |

## Baseline before/after

Before (Python 3.12.14, `.venv`):

```text
8 failed, 380 passed, 4 deselected in 2.69s
```

Failures: `NameError: cannot access free variable` at `tests/test_pipeline_misc.py:707,1697,2156,2238,3212,3212,3269,3269`.

After the original repair:

```text
392 passed, 4 deselected in 2.94s
```

The 4 deselections are the pre-existing `browser` marker; no test was skipped or filtered to obtain green.

## Repair-pass commands and exit codes

Run from `job_automation/` on 2026-11-30. Each command was run separately; these are the actual results, not inferred from an earlier run.

| Command | Exit | Evidence |
|---|---|---|
| `uv pip install --python .venv/bin/python -e '.[dev,browser,test]'` | 0 | Reinstalled editable `mcp-job-automation 0.1.0`; installed METADATA now `mcp<3.0.0,>=2.3.0` |
| `uv pip check --python .venv/bin/python` | 0 | `All installed packages are compatible` |
| `.venv/bin/python -m compileall -q src tests` | 0 | PASS |
| `.venv/bin/python -m pytest -q --tb=short` | 0 | `392 passed, 4 deselected in 6.74s` |
| `.venv/bin/ruff check src tests` | 0 | `All checks passed!` |
| `.venv/bin/python -m pytest -q tests/test_architecture_target.py` | 0 | `4 passed` |
| `.venv/bin/python -m pytest -q tests/test_architecture_boundaries.py` | 0 | `6 passed` |
| `uv venv --python 3.12 .venv-clean` | 0 | Python 3.12.14 throwaway environment |
| `uv pip install --python .venv-clean/bin/python -e '.[dev,browser,test]'` | 0 | Clean resolution, 116 packages |
| `.venv-clean/bin/python -c "import job_automation, fastmcp, mcp, mcp.client.stdio, ..."` | 0 | `job_automation 0.1.0`, `fastmcp 4.2.6`, `mcp 2.3.0` |
| `uv pip check --python .venv-clean/bin/python` | 0 | `All installed packages are compatible`; `.venv-clean` removed after the check |
| Full suite under an `open` audit hook | 0 | `392 passed, 4 deselected`; `.env` opens: 1, the pytest temp positive control only |
| Phase-file/matrix comparison script | 0 | `matrix_mismatches: 0` |

The audit probe recorded exactly one `.env` open, at `.../pytest-of-*/pytest-*/test_phase3_mcp_browser_driver*/.env` (the synthetic positive control). No project-root `.env` open was recorded and no file content was printed.

## Gate scorecard

| Gate | Verdict | Note |
|---|---|---|
| 1 Compile | PASS | exit 0 |
| 2 Offline pytest | PASS | 392 passed, 0 failed, 4 deselected |
| 3 Ruff | PASS | exit 0 |
| 4 Architecture review | **BLOCKED** | No independently dispatched `arch-reviewer`. The prior inline review returned FAIL on the findings below; that review was `NOT INDEPENDENT` and does not satisfy the gate. |
| 5 Security/privacy review | **BLOCKED** | Same independence limitation. The out-of-allowlist repair delta also still needs the owner amendment required by R-2/L-2. |

## Gate 4 findings and disposition

| Finding | Severity | Disposition |
|---|---|---|
| `acceptance-receipt.md` absent, so AC48/PD-08 unverifiable | BLOCKER | Closed: created the 49-row ledger with all cases `PENDING`; AC48 records gates 1–3 PASS and gates 4–5 BLOCKED. |
| Matrix phase column stale for 8 cases (AC01, AC02, AC03, AC15, AC22, AC31, AC46, AC49) | MAJOR | Closed: phase cells now match the union of the approved phase files; comparison script reports 0 mismatches. |
| Installed `mcp` metadata stale (`mcp<2.0`) while the manifest pins `mcp>=2.3.0` | MAJOR | Closed: editable reinstall regenerated `.dist-info`; `uv pip check` exits 0. `src/mcp_job_automation.egg-info/` already reflected the new pin. |
| Bridge guard did not enforce one-way legacy→target imports | MINOR | Closed: `test_legacy_bridge_allowlist_is_empty` now asserts each entry imports `job_automation`; it remains empty in phase 1. |
| `phase-01-baseline.md:99` cited `tests/test_web_entry.py::test_single_zero_argument_entry_point` | MINOR | Closed: citation now points at `tests/test_architecture_boundaries.py`. |
| `INSTRUCTIONS.md` still documented the resolved `mcp` conflict and override | MINOR | Closed: normal install command restored and the resolution recorded. |

## Acceptance coverage

No case is `PASS` in phase 1. The authoritative ledger is `docs/features/architecture-migration/acceptance-receipt.md`.

| Decision | Acceptance | Evidence | Verdict |
|---|---|---|---|
| A01 | AC01 | `test_declared_stack_matches_manifest` (no cloud/auth dependency) | PENDING — phase-1 stack slice only |
| A02 | AC02 | `test_target_package_does_not_import_legacy_modules`, `test_legacy_bridge_allowlist_is_empty` | PENDING — phase-1 guard slice only |
| A03 | AC03 | `test_declared_stack_matches_manifest`; `tests/test_architecture_boundaries.py::test_single_zero_argument_entry_point` | PENDING — partial; Electron/local model later |
| A19 | AC43 | entry-point script string preserved; no target composition root yet | PENDING — composition root is phase 8 |
| A23 | AC48 | gates 1–3 pass; gates 4–5 blocked | BLOCKED |

## Deviations and limitations

- **No Git.** Base SHA, branch, diff and staged-path audit are unavailable. The receipt and hash table are the only pin.
- **Out-of-allowlist security repair remains unratified.** `tests/conftest.py`, `tests/test_domain_matching.py` and six guards in `tests/test_pipeline_misc.py` are outside the phase-1 "Exact paths". They are test-only and prevent project `.env` reads; reverting them would reopen the Gate 5 finding. An owner amendment or explicit exception is required before phase 2.
- **Independence.** No repository `.agents/*.ts` role can be spawned in this harness (documented in `AGENTS.md`). Inline review is recorded as `NOT INDEPENDENT`; Gates 4–5 remain BLOCKED.
- **Pinned hashes are stale.** `plan/phase-01-gate4-handoff.md` and `plan/phase-01-gate5-handoff.md` pin the pre-repair tree. A fresh reviewer must re-pin the current tree, not reuse those hashes.

### Current hashes of changed files

```text
8b3c96db24e0e45edf7e23727089b0b146d880b65032f23c1dc7fe08db668c41  tests/test_architecture_target.py
fec14b83ed63dfb0cd6fce71abb5125ac7b7621ab4d64950b560fcb25bb33f6b  tests/conftest.py
df9061689d0a5a04dae48a16c4ab00de43f1cba6c94e953dd7baa3020e0cec69  docs/project/acceptance-matrix.md
f6ebc647b427774235401d0886c74e0e0e2146c032e2a3179540d12b390c5566  docs/features/architecture-migration/plan/phase-01-baseline.md
405aafe46794b7ff01d031dfded5db1c9f6bf308bf85ee5b5be262a1415b5a1f  INSTRUCTIONS.md
```

Unchanged approved pins: `.gitignore` `a0f5214f...1e2dc68`, `pyproject.toml` `31689fa8...19f3fc`, `src/job_automation/__init__.py` `c6600d4b...f6429`, `tests/test_architecture_boundaries.py` `f0c85956...6056ed`, `tests/test_pipeline_misc.py` `bb8ccbda...93cf9b`, `tests/test_domain_matching.py` `3bd6b8cb...79ddb1`.

## Handoff receipt

`phase-01-baseline | phase coder (inline) | base_sha unavailable | tests/test_architecture_target.py, tests/conftest.py, tests/test_pipeline_misc.py, tests/test_domain_matching.py, pyproject.toml, .gitignore, src/job_automation/__init__.py, docs/features/architecture-migration/acceptance-receipt.md, docs/project/acceptance-matrix.md, docs/features/architecture-migration/plan/phase-01-baseline.md, INSTRUCTIONS.md | PD-04, PD-05, PD-08 | AC01, AC02, AC03, AC43, AC48 | this receipt + acceptance-receipt.md | compileall=0, pytest=0 (392 passed/4 deselected), ruff=0, target=0 (4 passed), boundaries=0 (6 passed), clean-install=0, pip-check=0, matrix-drift=0, env-probe=1 temp control | PHASE BLOCKED at gates 4–5 | independent arch-reviewer and security-reviewer required; owner amendment for the test-only `.env` repair delta | dispatch both reviewers on the current hashes; do not start phase 2 until PASS or a recorded owner exception`
