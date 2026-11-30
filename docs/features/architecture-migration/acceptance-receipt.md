# Acceptance receipt — architecture migration

**Created:** phase 1, 2026-11-30 (PD-08) · **Last updated:** 2026-11-30 repair pass.
**Rule:** one row per `AC01`–`AC49`. A case becomes `PASS` only when its required behavior is observed or independently reviewed. Document existence, an implementer narrative or a later-phase plan is not evidence. Phase numbers are the union of the approved phase coverage tables, verified against `docs/project/acceptance-matrix.md` with 0 mismatches.
**Base SHA:** unavailable. `job_automation/` is not a Git repository; `git rev-parse HEAD` exits 128. No branch, commit or staged-path audit is claimed.

## Phase-1 gate receipt (AC48 / A23)

Run from `job_automation/` on 2026-11-30. Each command was run separately; these are its actual results.

| Command | Exit | Result |
|---|---|---|
| `uv pip install --python .venv/bin/python -e '.[dev,browser,test]'` | 0 | Reinstalled editable `mcp-job-automation 0.1.0`; installed METADATA now `mcp<3.0.0,>=2.3.0` |
| `uv pip check --python .venv/bin/python` | 0 | `All installed packages are compatible` |
| `.venv/bin/python -m compileall -q src tests` | 0 | PASS |
| `.venv/bin/python -m pytest -q --tb=short` | 0 | `392 passed, 4 deselected in 6.74s` |
| `.venv/bin/ruff check src tests` | 0 | `All checks passed!` |
| `.venv/bin/python -m pytest -q tests/test_architecture_target.py` | 0 | `4 passed` |
| `.venv/bin/python -m pytest -q tests/test_architecture_boundaries.py` | 0 | `6 passed` |
| `uv venv --python 3.12 .venv-clean` | 0 | Python 3.12.14 throwaway environment |
| `uv pip install --python .venv-clean/bin/python -e '.[dev,browser,test]'` | 0 | Clean resolution; `fastmcp 4.2.6`, `mcp 2.3.0` |
| `.venv-clean/bin/python -c "import job_automation, fastmcp, mcp, mcp.client.stdio, ..."` | 0 | `job_automation 0.1.0`, `fastmcp 4.2.6`, `mcp 2.3.0` |
| `uv pip check --python .venv-clean/bin/python` | 0 | `All installed packages are compatible`; `.venv-clean` removed after the check |
| Full suite under an `open` audit hook | 0 | `392 passed, 4 deselected`; `.env` opens: 1, the pytest temp positive control only |
| Phase-file/matrix comparison script | 0 | `matrix_mismatches: 0` |

**Gate status:** 1 compile PASS · 2 offline pytest PASS · 3 Ruff PASS · 4 architecture review **BLOCKED** (no independently dispatched reviewer; inline review is `NOT INDEPENDENT`) · 5 security/privacy review **BLOCKED** (same independence limitation; the out-of-allowlist security repair also lacks the owner amendment required by R-2/L-2). No gate is claimed as independently passed.

## Case ledger

| Case | Decision | Phases | Status | Evidence |
|---|---|---|---|---|
| AC01 | A01 | 1, 2, 3, 8, 9 | PENDING | Phase-1 slice only: `tests/test_architecture_target.py::test_declared_stack_matches_manifest` rejects cloud/auth dependencies; single-Candidate startup smoke is later. |
| AC02 | A02 | 1, 2, 3, 8, 9 | PENDING | Phase-1 slice only: target→legacy AST guard and empty bridge allowlist; component/cycle/IO rules arrive in phases 2–8. |
| AC03 | A03 | 1, 4, 8, 9 | PENDING | Partial: declared-stack guard plus `tests/test_architecture_boundaries.py::test_single_zero_argument_entry_point`; Electron and local-model default are later. |
| AC04 | A04 | 3 | PENDING | Phase-3 SQLite/migration tests not yet produced. |
| AC05 | A04 | 3, 6, 8 | PENDING | Phase-3 artifact containment and later render/API evidence not yet produced. |
| AC06 | A05 | 2, 3 | PENDING | Phase-2 merge/stable-ID tests not yet produced. |
| AC07 | A05 | 2 | PENDING | Phase-2 Candidate schema test not yet produced. |
| AC08 | A05 | 2, 3, 7 | PENDING | Phase-2 CAS/conflict tests not yet produced. |
| AC09 | A05 | 2, 5 | PENDING | Phase-2 interests and phase-5 invalidation tests not yet produced. |
| AC10 | A06 | 2, 3, 5 | PENDING | Phase-2 catalog/relation tests not yet produced. |
| AC11 | A06 | 2, 5 | PENDING | Phase-2 equivalence/experience tests not yet produced. |
| AC12 | A06 | 2, 5 | PENDING | Phase-2 pure-resolver tests not yet produced. |
| AC13 | A07 | 5 | PENDING | Phase-5 discovery tests not yet produced. |
| AC14 | A07 | 5, 9 | PENDING | Phase-5/9 expansion tests not yet produced. |
| AC15 | A08 | 3, 5, 7, 9 | PENDING | Phase-3 terminal-alias, phase-5 discovery and phase-7 graph tests not yet produced. |
| AC16 | A09 | 5 | PENDING | Phase-5 eligibility/experience boundary tests not yet produced. |
| AC17 | A09 | 5 | PENDING | Phase-5 coverage/score boundary tests not yet produced. |
| AC18 | A09 | 5 | PENDING | Phase-5 scoring/preferred-qualification tests not yet produced. |
| AC19 | A10 | 6 | PENDING | Phase-6 single-draft test not yet produced. |
| AC20 | A10 | 6 | PENDING | Phase-6 factual-validation/repair tests not yet produced. |
| AC21 | A10 | 6 | PENDING | Phase-6 render/roundtrip tests not yet produced. |
| AC22 | A11 | 4, 7, 8 | PENDING | Phase-4 gateway, phase-7 worker and phase-8 UI tests not yet produced. |
| AC23 | A11 | 7 | PENDING | Phase-7 shared-batch test not yet produced. |
| AC24 | A11 | 7 | PENDING | Phase-7 liveness matrix not yet produced. |
| AC25 | A11 | 7 | PENDING | Phase-7 reusable-question dedupe test not yet produced. |
| AC26 | A11 | 7, 9 | PENDING | Phase-7 quota tests not yet produced. |
| AC27 | A12 | 6, 7 | PENDING | Phase-6/7 graph-shape tests not yet produced. |
| AC28 | A12 | 6, 7 | PENDING | Phase-6/7 state/replay tests not yet produced. |
| AC29 | A12 | 7 | PENDING | Phase-7 deterministic-fill/ToolNode tests not yet produced. |
| AC30 | A13 | 4, 7, 9 | PENDING | Phase-4 gateway priority tests not yet produced. |
| AC31 | A13 | 4, 5 | PENDING | Phase-4 fake-adapter and phase-5 scraper-port tests not yet produced. |
| AC32 | A14 | 7 | PENDING | Phase-7 BlockerPolicy table tests not yet produced. |
| AC33 | A14 | 7 | PENDING | Phase-7 auth/MCP tests not yet produced. |
| AC34 | A14 | 7 | PENDING | Phase-7 legal-fact/EEO tests not yet produced. |
| AC35 | A14 | 7 | PENDING | Phase-7 payment/verification skip tests not yet produced. |
| AC36 | A15 | 6, 7, 8 | PENDING | Phase-6/7/8 review/revision tests not yet produced. |
| AC37 | A15 | 7, 8 | PENDING | Phase-7 no-submit-port and phase-8 verification tests not yet produced. |
| AC38 | A16 | 3, 7, 9 | PENDING | Phase-3 skip-record and phase-7 cleanup tests not yet produced. |
| AC39 | A17 | 9 | PENDING | Phase-9 report test not yet produced. |
| AC40 | A17 | 9 | PENDING | Phase-9 Notion test not yet produced. |
| AC41 | A18 | 8 | PENDING | Phase-8 REST/SSE tests not yet produced. |
| AC42 | A18 | 8 | PENDING | Phase-8 ack/replay/gap tests not yet produced. |
| AC43 | A19 | 1, 8, 9 | PENDING | Phase 1 preserves only the script string via `tests/test_architecture_boundaries.py::test_single_zero_argument_entry_point`; the composition root and shutdown behavior are phase 8. |
| AC44 | A20 | 3, 7 | PENDING | Phase-3 attempt marker and phase-7 unknown-submit tests not yet produced. |
| AC45 | A20 | 3, 7, 9 | PENDING | Phase-3 restart and phase-7/9 unresolved-state tests not yet produced. |
| AC46 | A21 | 3, 4, 7, 9 | PENDING | Phase-3 Keychain, phase-4 no-secret-default and phase-7 reference-only tests not yet produced. |
| AC47 | A22 | 4, 8 | PENDING | Phase-4 Settings validation tests not yet produced. |
| AC48 | A23 | 1–9 | PENDING | Phase-1 gates 1–3 pass; gates 4–5 are BLOCKED because independent reviewers could not be dispatched. See the phase-1 gate receipt above. |
| AC49 | A24 | 8, 9 | PENDING | Phase-8 logging tests not yet produced. |

## Maintenance rule

Each phase updates only its rows after its gates run, records the exact command/exit evidence, and keeps every unobserved or blocked case out of `PASS`. The final integration phase must account for all 49 rows; a missing approved requirement cannot be silently deferred.
