# Agent task packet — Phase 1 Gate 5 security/privacy review

- Feature slug / phase / role: `architecture-migration` / phase 1 (`phase-01-baseline`) / `security-reviewer` (independent, read-only)
- Checkout: `job_automation/`, branch `main`, no remote. **The pin is the SHA-256 table in `plan/phase-01-gate5-handoff.md` §3, not the commit id.** The baseline commit `69ecef5` was created after phase 1 was implemented and is followed by docs-only commits, so `HEAD` is expected to be later than it; a differing `HEAD` is not a tree change. Verify all 8 hashes first — a code/config hash mismatch is `BLOCKED — TREE CHANGED`. A Git diff cannot show the original phase-1 change.
- Task mode: VERIFY (read-only source). Do not edit, create, delete or commit any repository file, and `git status --porcelain` must show no change you made. **One unrelated modification is expected and is not part of this gate:** `docs/features/architecture-migration/research.md` was changed by a process outside this review and is deliberately left uncommitted by the coordinator. Treat it as out of scope — do not review, revert or commit it, and do not count it as a tree change. Any other unexpected modification is a finding.
- Desired outcome: a fresh independent `GATE_5_SECURITY_VERDICT` on the phase-1 change set, including the post-review dotenv repair, plus an explicit `PHASE_CLOSE: YES | NO` and the exact conditions that remain.

This is a **fresh** review. The earlier Gate 5 verdict was invalidated by the security repair recorded in `receipts/phase-01.md`. Do not rely on the earlier inline review.

## Authority and scope

- Gate 2 approval: `docs/features/architecture-migration/plan/readme.md` §8 (2026-11-29), including PD-04, PD-05 and PD-08.
- Approved phase contract: `docs/features/architecture-migration/plan/phase-01-baseline.md`.
- Gate 1 architecture: `docs/features/architecture-migration/architecture.md` §§4.4, 12, 13 phase 1 and 15.2 item 5.
- Approved decisions: A15 (no-submit/manual approval), A21 (private data/Keychain), A23 (testing/gates), A24 (logs).
- Acceptance IDs for this review: AC37, AC46, AC48, AC49. Review the phase-1 slice only; do not re-review unimplemented phases.
- Read the dispatcher-supplied `AGENTS.md` and standards. Read only the paths below plus the phase contract and cited policy sections. **Never open or print `.env`, `.env.*`, Keychain values, `credentials/`, `data/`, `output/`, `resumes/`, `runs/`, `.browser_profile/`, mailboxes, raw logs or caches.**

## Exact change set to review

Created:

- `src/job_automation/__init__.py` — import-free namespace marker; docstring and `__version__ = "0.1.0"` only.
- `tests/test_architecture_target.py` — four guards, including `test_no_submit_capability_surface` (line 99).
- `tests/conftest.py` — test isolation: `PYTHON_DOTENV_DISABLED` assigned unconditionally at line 10 (the `setdefault` form was replaced after R-1); `FASTMCP_ENV_FILE` forced to a nonexistent sentinel at lines 11–14.

Modified:

- `tests/test_pipeline_misc.py` — `from __future__ import annotations` at line 4; dotenv guards at lines 173, 365, 1234, 2169, 2735 and 2787, immediately before test-side `ICloudMcpVerificationReader` / `OllamaLLMClient` construction.
- `tests/test_domain_matching.py` — dotenv guard at line 125, before `OllamaLLMClient()` at line 193.
- `tests/test_architecture_boundaries.py` — wall-clock assertion removed from `test_inward_only_imports_and_web_package_confinement` (line 30); the no-submit guard remains.
- `pyproject.toml` — `mcp>=2.3.0,<3.0.0` at line 53; `job_automation*` package include at line 81.
- `.gitignore` — `.venv-*/` at line 3.

Recorded evidence and known exposure: `docs/features/architecture-migration/receipts/phase-01.md` §“Post-review security repair”. It records three reads of the project `.env` during `test_icloud_command_expansion_read_only_env_and_url_security` and one import-time read through `fastmcp` before the repair; no values were printed. The earlier “`.env` was not opened” statement is withdrawn. The repair is outside the phase-1 approved change set; an owner amendment is required.

Phase-1 paperwork exists and must be verified, not assumed missing: `docs/features/architecture-migration/acceptance-receipt.md` (49 rows; AC43 and AC48 `PENDING`) and the `Phase` column in `docs/project/acceptance-matrix.md` (the receipt claims 0 mismatches). Confirm the row count and the matrix sync; a missing row or stale cell blocks AC48. Do not edit them.

## Review questions — answer each with `path:line`

1. **Dotenv containment.** Does `tests/conftest.py` reliably prevent `.env` reads across collection and the full suite? Evaluate:
   - Line 10 was `setdefault`, which let an ambient `PYTHON_DOTENV_DISABLED=0` or another falsey value re-enable loading. It now assigns unconditionally. Confirm that the assignment is unconditional, runs before collection, and that an exported falsey value cannot re-enable loading; if it can, that is a blocker, not a low finding.
   - `FASTMCP_ENV_FILE` points at a nonexistent sentinel; does fastmcp read it before conftest runs?
   - Is every test-side `load_dotenv()` path covered, including `src/infrastructure/ollama_client.py:66` and `src/infrastructure/icloud_mcp_client.py:157,167`, and every constructor site?
2. **Residual exposure.** The receipt records prior `.env` reads. Assess whether values could have reached logs, `__pycache__`, `.pytest_cache`, assertion output, coverage files, test artifacts or subprocesses. Do not open `.env`; state what can and cannot be determined without it.
3. **Guard quality.** Do the `monkeypatch.setenv` guards alter production behavior, mask a test failure, or make a test environment-dependent? Are they present before every relevant construction, and do they restore state cleanly?
4. **Secrets/PII.** Inspect the changed test files and new tests for real secrets, personal data or copied `.env` content. Confirm fixtures are synthetic.
5. **No-submit boundary.** Verify `test_no_submit_capability_surface` and the existing legacy guard still reject submit/JS surfaces; confirm no target route, method, tool or UI control adds submission or arbitrary evaluation.
6. **Dependency security.** The phase changes the `mcp` pin to `>=2.3.0,<3.0.0`. Note any security-relevant consequence for the FastMCP/MCP surface. No install was performed by phase 1; do not install anything.
7. **Scope and authorization.** The repair touches `tests/conftest.py` and `tests/test_domain_matching.py`, outside the approved allowlist. State whether the repair is security-acceptable, and whether a fresh owner amendment is required before phase 2. Also flag any policy conflict.
8. **Privacy audit.** With no Git metadata, no staged-path audit is possible. Confirm whether any private path was created, modified or read in the recorded change set, and what remains unverifiable.

## Commands and evidence

**Do not run `pytest`, `compileall` or `ruff`, and do not run the audit-hook probe yourself.** This dispatch runs in a read-only sandbox with no writable temporary directory, so pytest aborts before collection (observed: exit 1, "no usable temporary directory"). A pytest result from this sandbox measures the sandbox, not the tree — do not report any gate exit code as your own execution.

Execution and probe evidence is supplied below by the coordinator from the same checkout, captured 2026-11-30 at `HEAD 93805a4` (docs-only commits followed; the pinned hashes are unchanged).

| Command / probe | Exit | Observed |
|---|---:|---|
| `.venv/bin/python -m compileall -q src tests` | 0 | no output |
| `.venv/bin/python -m pytest -q --tb=short` | 0 | `392 passed, 4 deselected` |
| `.venv/bin/ruff check src tests` | 0 | `All checks passed!` |
| audit-hook `.env` probe, default environment | 0 | `392 passed, 4 deselected`; `ENV_OPEN_HITS 1` |
| same probe with `PYTHON_DOTENV_DISABLED=0` exported | 0 | `392 passed, 4 deselected`; `ENV_OPEN_HITS 1` |

The single hit in both probe runs was `…/pytest-of-…/pytest-858/test_phase3_mcp_browser_driver0/.env` and `…/pytest-859/…/.env` respectively — the synthetic temp positive control written by `tests/test_pipeline_misc.py:2472`. No project-root `.env` was opened, and no file content was printed. The second run answers R-1: an inherited falsey `PYTHON_DOTENV_DISABLED=0` does not re-enable loading, because `tests/conftest.py:10` assigns unconditionally.

Adjudicate this evidence against the code; do not re-derive it by execution. Pure-read inspection (`rg`, `sed`, `nl`, AST reading, `git ls-files`, `git status`) is allowed. Forbidden: reading, printing, copying or grepping the content of `.env` or `.env.*`, using the Keychain, mail, ATS sessions, browser profiles or résumés, installing a package, modifying a tracked file, staging or committing. Mark any claim you cannot verify as `NOT VERIFIED` rather than inferring a pass.

## Deliverable

Return:

- `GATE_5_SECURITY_VERDICT: PASS | CHANGES_REQUESTED | BLOCKED`
- `PHASE_CLOSE: YES | NO`, with the exact remaining conditions
- Findings: severity (`blocker` / `major` / `minor`), `path:line`, violated policy/contract, and the exact required fix
- Acceptance mapping for AC37, AC46, AC48 and AC49 as `PASS` / `FAIL` / `BLOCKED` / `NOT_APPLICABLE`, with evidence
- Residual-risk statement covering the prior `.env` reads and what cannot be verified
- Limitations, including the missing Git diff, base SHA and staged-path audit
- Receipt line: `task_id | role | base_sha | paths | decision_ids | acceptance_ids | artifacts | evidence | verdict | blockers | next permitted action`

No source edits, no live actions, no invented commands or results. If a required check cannot be performed read-only, report the limitation rather than inferring a pass.
