# Phase 9 — Report/analyzer, entry-point cutover and legacy removal

**Status:** APPROVED at Gate 2 (2026-11-29); ready to execute after phase 8 PASS and the rollback precondition below. **Depends on:** phase 8 PASS and the rollback precondition below. **Owner:** phase coder + lead; independent architecture/security reviewers.
**Approved design:** §5.6, §8.5, §9, §13 phase 9; A17, ADR-01/§4.4 removal.
**Plan decisions:** PD-06 (inventory executes this phase).

## Hard precondition — no deletion without rollback evidence

`job_automation/` currently has **no Git metadata**. Before this phase deletes or rewrites any legacy file, the owner must provide one of:

1. a Git repository with `git rev-parse HEAD` succeeding and a recorded clean/known dirty tree (`git status --short`), or
2. a verified archive of the checkout plus its sha256 and a tested restore command.

If neither exists, phase 9 stops at `BLOCKED` after the additive work (report/analyzer/Notion) and performs **no** deletion or entry-point removal. The receipt records the blocker. This is not waivable by the coder.

## Goal and approved decisions

Add the end-run report and analyzer (one call, three projects, includes skips), optional Notion for confirmed APPLIED only, then switch the `job-agent` entry point to the target app, migrate/retire the legacy test lane per the phase-8 inventory, remove the one-way bridges and legacy packages, and run the final integrated synthetic smoke.

## Exact paths

Create:

- `src/job_automation/orchestration/report.py`
- `src/job_automation/infrastructure/notion/__init__.py`
- `src/job_automation/infrastructure/notion/client.py`
- `tests/test_target_report.py`
- `tests/test_target_notion.py`
- `tests/test_target_entrypoint.py`
- `tests/test_target_integration.py`
- `docs/features/architecture-migration/receipts/phase-09.md`

Modify:

- `pyproject.toml` (`[project.scripts] job-agent = "job_automation.presentation.api:web_main"`; package include becomes `job_automation*` only)
- `src/job_automation/presentation/api.py` (zero-argument `web_main`, port/validation/test-lane behavior preserved)
- `src/job_automation/orchestration/run_manager.py` (report handoff)
- `README.md`, `INSTRUCTIONS.md`, `AGENTS.md` (target startup/entry point; legacy status removed)
- `docs/architecture.md` (status: target implementation current)
- `docs/project/acceptance-matrix.md` (final phase/status note only)
- `docs/features/architecture-migration/acceptance-receipt.md` (final verdicts)
- `tests/test_architecture_target.py` (bridge allowlist must be empty; legacy packages absent)

Delete (only after the precondition and the phase-8 inventory are approved):

- `src/domain/`, `src/application/`, `src/infrastructure/`, `src/persistence/`, `src/presentation/` — every file the inventory marks removed.
- Legacy test files the inventory marks delete/rewrite; every retained behavior must have a target test before deletion.
- `mcp_job_automation.egg-info/` is generated metadata, not source; removal is optional and not counted as legacy behavior.

Excluded from deletion: `docs/features/**` historical records, `frontend/DESIGN.md`, fixtures, the owner's runtime data, `.env`, and any archive.

## Contracts

- `report.py`: `RunReport` counts requested vs confirmed, applied/skipped/`SUBMISSION_UNKNOWN`, shortfall, and per-job terminal reason/link; `CareerAnalyzer.analyze(report, skipped_jobs)` makes exactly one LLM call at `LLMPriority.ANALYZER` after all workers and tailoring finish, suggesting three projects and including gaps from skipped jobs. No analyzer call during the run; failure yields a typed report section, not a status change.
- `notion/client.py`: optional; called only for records whose persisted state is `APPLIED`; disabled means no network call; failure is logged redacted and never changes application state.
- Entry point: `web_main(argv=[])` retains zero-argument behavior, loopback binding, `JOB_AGENT_WEB_PORT` validation, test-lane banner, redaction filter, lazy web imports and lifespan shutdown. `presentation.web_api:web_main` compatibility is removed only after `tests/test_target_entrypoint.py` passes.
- Removal order: (1) add target report/analyzer/Notion; (2) switch entry point and add entry-point tests; (3) migrate retained legacy tests to target imports and delete duplicates per inventory; (4) empty the bridge allowlist and remove shim modules; (5) delete legacy packages; (6) run the full suite and integrated smoke. Any failure stops before the next removal step.

## Tests and acceptance

`tests/test_target_report.py`:

- `test_report_counts_requested_confirmed_applied_skipped_and_unresolved` — AC39.
- `test_report_includes_skips_with_reason_and_shortfall` — AC38/AC39.
- `test_analyzer_one_call_three_projects_includes_skipped_gaps` — AC39.
- `test_analyzer_runs_after_workers_and_tailoring_and_failure_does_not_change_status` — AC30/AC39.

`tests/test_target_notion.py`:

- `test_notion_only_receives_confirmed_applied_records` — AC40.
- `test_notion_disabled_makes_no_call_and_failure_preserves_status` — AC40.

`tests/test_target_entrypoint.py`:

- `test_zero_argument_entry_point_binds_loopback_and_validates_port` — AC03/AC43.
- `test_entry_point_uses_target_bootstrap_and_closes_resources` — AC43.
- `test_test_lane_banner_and_redaction_filter_are_preserved` — AC49.

`tests/test_target_integration.py` (fake ATS, fake LLM, synthetic candidate; no network/browser/mail):

- `test_synthetic_end_to_end_target_count_two_workers_and_no_live_actions` — AC01/AC26.
- `test_expansion_policy_and_terminal_exclusions_hold_across_restart` — AC14/AC15.
- `test_restart_preserves_terminal_and_unresolved_history` — AC45.
- `test_skips_and_rejections_appear_in_report_and_history` — AC38.
- `test_no_private_paths_secrets_or_runtime_data_in_repository_tree` — AC46.
- `test_logs_contain_no_raw_prompts_or_pii` — AC49.
- `test_legacy_packages_are_absent_and_bridge_allowlist_is_empty` — AC02.

## Rollback

- Before deletion: revert the additive report/Notion files and the entry-point change; legacy remains authoritative.
- After deletion: restore the owner archive or the recorded Git commit, then reconcile against the current SQLite database. Never restore an older database that would drop Candidate revisions, APPLIED/SKIPPED history or `SUBMISSION_UNKNOWN` reservations; if the restored code cannot read the current schema, refuse startup and retain the database (§8.5).
- No down-migration. No deletion of `docs/features/**` or owner runtime data.

## Quality gates

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
cd frontend && npm run typecheck && npm run lint && npm test && npm run build
```

Run each command separately and record exit codes. The integrated smoke uses `tests/support/fake_ats.py`, a fake LLM and `tmp_path`; it does not contact Ollama, an ATS, email or Keychain. Gates 4–5 review the final diff, the removal inventory, the rollback evidence and the privacy audit.

## Decision and acceptance coverage

| Decision | Acceptance | Exact planned evidence |
|---|---|---|
| A01 | AC01 | `test_target_integration.py::test_synthetic_end_to_end_target_count_two_workers_and_no_live_actions` |
| A02 | AC02 | `test_target_integration.py::test_legacy_packages_are_absent_and_bridge_allowlist_is_empty` |
| A03 | AC03 | `test_target_entrypoint.py::test_zero_argument_entry_point_binds_loopback_and_validates_port`; Electron evidence from phase 8 |
| A07 | AC14 | `test_target_integration.py::test_expansion_policy_and_terminal_exclusions_hold_across_restart` |
| A08 | AC15 | same integration test |
| A11 | AC26 | `test_target_integration.py::test_synthetic_end_to_end_target_count_two_workers_and_no_live_actions` |
| A13 | AC30 | `test_target_report.py::test_analyzer_runs_after_workers_and_tailoring_and_failure_does_not_change_status` |
| A16 | AC38 | `test_target_integration.py::test_skips_and_rejections_appear_in_report_and_history` |
| A17 | AC39, AC40 | `test_target_report.py`; `test_target_notion.py` |
| A19 | AC43 | `test_target_entrypoint.py::test_entry_point_uses_target_bootstrap_and_closes_resources` |
| A20 | AC45 | `test_target_integration.py::test_restart_preserves_terminal_and_unresolved_history` |
| A21 | AC46 | `test_target_integration.py::test_no_private_paths_secrets_or_runtime_data_in_repository_tree` |
| A24 | AC49 | `test_target_entrypoint.py::test_test_lane_banner_and_redaction_filter_are_preserved`; integration log test |
| A23 | AC48 | all commands, frontend checks and independent reviews; final `acceptance-receipt.md` accounts for all 49 cases |

After this phase, `acceptance-receipt.md` must show every AC as `PASS`, `BLOCKED` or an owner-authorized deferral; any `PENDING` row blocks the final handoff.
