# Agent task packet — Phase 1 Gate 4 architecture review

- Feature slug / phase / role: `architecture-migration` / phase 1 (`phase-01-baseline`) / `arch-reviewer` (independent, read-only)
- Checkout: `job_automation/`, branch `main` at `69ecef56c6812c1612dcaa1ca3a04dce8a6573db` (post-hoc baseline: created after phase 1 implemented, so `git diff` cannot show the phase-1 change itself; it records the delivered tree, 235 tracked files, no remote). Verify the gate hashes in `plan/phase-01-gate4-handoff.md` §3 before reviewing; a mismatch is `BLOCKED — TREE CHANGED`.
- Task mode: VERIFY (read-only source). Do not edit, create, delete or commit any repository file. You may run the read-only gate commands below; their only writes are Git-ignored caches, and `git status --porcelain` must be empty when you finish.
- Desired outcome: an independent `GATE_4_ARCH_VERDICT` on the phase-1 change set, plus an explicit `PHASE_CLOSE: YES | NO` and the exact conditions that remain.

## Authority and scope

- Gate 2 approval: `docs/features/architecture-migration/plan/readme.md` §8 (2026-11-29), including PD-04, PD-05 and PD-08.
- Approved phase contract: `docs/features/architecture-migration/plan/phase-01-baseline.md`.
- Gate 1 architecture: `docs/features/architecture-migration/architecture.md` §§4.4, 12, 13 phase 1 and 15.2 item 5.
- Approved decisions: A02 (DDD/Hexagonal boundaries), A19 (constructor DI), A23 (testing/gates).
- Acceptance IDs for this review: AC01, AC02, AC03, AC43, AC48. Review the phase-1 slice only; do not re-review unimplemented phases.
- Read the dispatcher-supplied `AGENTS.md` and standards. Read only the paths below plus the phase contract and the cited architecture sections. Do not read `.env`, `.env.*`, `credentials/`, `data/`, `output/`, `resumes/`, `runs/`, `.browser_profile/`, caches, mailboxes or raw logs.

## Exact change set to review

Created:

- `src/job_automation/__init__.py` — import-free namespace marker; docstring and `__version__ = "0.1.0"` only.
- `tests/test_architecture_target.py` — four guards:
  - `test_target_package_does_not_import_legacy_modules` (line 65)
  - `test_legacy_bridge_allowlist_is_empty` (line 75)
  - `test_declared_stack_matches_manifest` (line 82)
  - `test_no_submit_capability_surface` (line 99)

Modified:

- `tests/test_pipeline_misc.py` — `from __future__ import annotations` at line 4; test-only dotenv guards at lines 173, 365, 1234, 2169, 2735 and 2787.
- `tests/test_architecture_boundaries.py` — the wall-clock assertion was removed from `test_inward_only_imports_and_web_package_confinement` (line 30); the AST scan and `violations == []` assertion remain.
- `pyproject.toml` — `mcp>=2.3.0,<3.0.0` at line 53; `job_automation*` added to the package include at line 81.
- `.gitignore` — `.venv-*/` at line 3.

Post-review security repair, added **outside** the phase-1 allowlist:

- `tests/conftest.py` — disables python-dotenv and points `FASTMCP_ENV_FILE` at a nonexistent sentinel before collection.
- `tests/test_domain_matching.py` — one dotenv guard at line 125.

Recorded evidence: `docs/features/architecture-migration/receipts/phase-01.md` (Gates 1–3 pass; Gates 4–5 blocked; post-review security repair and the withdrawn `.env` claim).

Known missing phase-1 documents: `docs/features/architecture-migration/acceptance-receipt.md` (required by PD-08) and the phase-column sync in `docs/project/acceptance-matrix.md`. Flag whether they block phase closure; do not edit them.

## Review questions — answer each with `path:line`

1. Is the change set behavior-preserving outside the two approved repairs? Did the annotation repair change any test body or fixture? Is removing the timing assertion the only assertion change?
2. Is `mcp>=2.3.0,<3.0.0` the only dependency change, and is the package include sufficient and correctly scoped?
3. Do the four target guards actually enforce the claimed boundaries? Check absolute/relative/aliased imports, the empty-bridge condition, false positives/negatives in the declared-stack test, and the submit-surface scan. Report any bypass a later phase could rely on.
4. Does the security repair alter test semantics, mask a failure, or introduce env-dependent behavior? Is it consistent with PD-05 and the phase-1 contract?
5. Is the repository still in the approved "legacy authoritative, target import-free" state? Verify `src/job_automation/` has no legacy, framework, IO, LLM, SQL, browser or filesystem imports and no runtime wiring.
6. Did any phase-1 change weaken an existing architecture guard or the no-submit boundary?
7. Are the missing acceptance artifacts a phase-close blocker under PD-08 and the phase-1 file? State the exact remediation.

## Commands and evidence

Reproduce the gates yourself and record the real exit code for each: `.venv/bin/python -m compileall -q src tests`, `.venv/bin/python -m pytest -q --tb=short` (392 passed, 4 deselected on the pinned tree), `.venv/bin/ruff check src tests`, and the two focused files `tests/test_architecture_target.py` (4 passed) and `tests/test_architecture_boundaries.py` (6 passed). Compare against the recorded numbers in `receipts/phase-01.md` and report any difference. These commands write only Git-ignored paths (`__pycache__/`, `.pytest_cache/`, `.ruff_cache/`); confirm `git status --porcelain` is empty afterwards.

Forbidden: modifying a tracked file, staging, committing, installing a package, and any command that reads `.env`, `credentials/`, `data/`, `resumes/`, `output/`, `runs/`, a browser profile or a mailbox. Read-only inspection (`rg`, `sed`, `nl`, AST reading) is allowed and expected. Mark any claim you cannot verify as `NOT VERIFIED` rather than inferring a pass.

## Deliverable

Return:

- `GATE_4_ARCH_VERDICT: PASS | CHANGES_REQUESTED | BLOCKED`
- `PHASE_CLOSE: YES | NO`, with the exact remaining conditions
- Findings: severity (`blocker` / `major` / `minor`), `path:line`, violated contract, and the exact required fix
- Acceptance mapping for AC01, AC02, AC03, AC43 and AC48 as `PASS` / `FAIL` / `BLOCKED` / `NOT_APPLICABLE`, with evidence
- Limitations, including the missing Git diff and base SHA
- Receipt line: `task_id | role | base_sha | paths | decision_ids | acceptance_ids | artifacts | evidence | verdict | blockers | next permitted action`

No source edits, no live actions, no invented commands or results. If a required check cannot be performed read-only, report the limitation rather than inferring a pass.
