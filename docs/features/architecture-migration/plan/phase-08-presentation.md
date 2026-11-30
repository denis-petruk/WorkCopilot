# Phase 8 — Composition, EventBus, REST/SSE, logging and desktop UI

**Status:** APPROVED at Gate 2 (2026-11-29); ready to execute after phase 7 PASS. **Depends on:** phase 7 PASS. **Owner:** phase coder + frontend designer; independent architecture/security reviewers.
**Approved design:** §5.8, §9, §10, §13 phase 8; ADR-08, ADR-11, ADR-14.
**Plan decisions:** PD-06 (removal inventory), PD-09 (settings compatibility), P06 Electron.

## Goal and approved decisions

Wire the target application through one composition root, add the notification-only EventBus and target REST/SSE with the existing external contract, add redacted bounded logging, and deliver the two-worker UI plus the sandboxed Electron shell. The legacy entry point and legacy composition remain authoritative; the target app is exercised directly by tests. Phase 9 performs the cutover.

## Exact paths

Create:

- `src/job_automation/bootstrap.py`
- `src/job_automation/presentation/__init__.py`
- `src/job_automation/presentation/api.py`
- `src/job_automation/presentation/dto.py`
- `src/job_automation/presentation/sse.py`
- `src/job_automation/presentation/composition.py`
- `src/job_automation/orchestration/run_manager.py`
- `src/job_automation/infrastructure/fs/logs.py`
- `tests/test_target_bootstrap.py`
- `tests/test_target_web_api.py`
- `tests/test_target_sse.py`
- `tests/test_target_logging.py`
- `docs/features/architecture-migration/legacy-removal-inventory.md`
- `frontend/src/ui/WorkerList.tsx`
- `frontend/tests/Workers.test.tsx`
- `frontend/electron/main.ts`
- `frontend/electron/preload.ts`
- `frontend/electron/README.md`
- `frontend/scripts/build-electron.mjs`
- `frontend/tests/electron.test.ts`

Modify:

- `src/job_automation/config.py` (`session_token: SecretStr | None`, repr disabled, phase-8 only)
- `src/job_automation/shared/events.py` (EventBus)
- `src/job_automation/orchestration/coordinator.py` (API-facing lifecycle)
- `frontend/src/contracts.ts`
- `frontend/src/App.tsx`
- `frontend/src/api/client.ts`
- `frontend/src/api/sse.ts`
- `frontend/src/screens/Review.tsx`
- `frontend/src/screens/Workspace.tsx`
- `frontend/src/screens/Question.tsx`
- `frontend/src/ui/RunRail.tsx`
- `frontend/package.json` (add `electron` devDependency and `build:electron` script)
- `frontend/package-lock.json`
- `frontend/tsconfig.json`
- `frontend/tests/App.test.tsx`
- `frontend/tests/Review.test.tsx`
- `frontend/tests/Workspace.test.tsx`
- `frontend/tests/sse.test.ts`
- `frontend/tests/contracts.test.ts`
- `frontend/tests/drift.test.ts`
- `tests/test_architecture_target.py` (presentation/bootstrap rules)
- `docs/features/architecture-migration/acceptance-receipt.md`
- `docs/features/architecture-migration/receipts/phase-08.md`

Delete: none. `src/presentation/*` and `tests/test_web_*.py` remain untouched until phase 9.

## Contracts

- `bootstrap.py`: sole composition root. `build_application(settings, *, test_lane=False) -> ApplicationContext` constructs adapters, repositories, gateway, graphs, coordinator, run manager and API dependencies; closes resources on shutdown. No module-level adapter construction, service locator, global mutable singleton or DI framework. `presentation/composition.py` is a thin test/dev call into bootstrap, not a second root.
- `shared/events.py`: `EventBus` per §5.8 — non-blocking publish after the state write, bounded subscriber queues, slow observer isolated, notification only (never sequences workflow). `RunEventBuffer` remains authoritative for replay/ack.
- `presentation/dto.py`: request/response models; existing `RunSnapshot` fields retained; worker/application fields additive only.
- `presentation/api.py`: all routes in §9.1; loopback bind; same-origin mutation guard; optional per-process session token on mutating routes (added only when configured, constant-time compare); stale interrupt → 409; artifact route PDF-only, contained, `no-store`; no submit-like route.
- `presentation/sse.py`: internal fact → existing six kinds (`progress`, `quality`, `interrupt`, `error`, `done`, `snapshot`) per §9.2. `done`/`error` only for run-terminal facts; an individual application outcome or recoverable worker failure is `progress` and must not close the stream or clear another worker's pending question/review. Critical pinning for `interrupt`, `error`, `done`, `quality`, application outcomes/failures until acked or covered by an authoritative snapshot; one oversized critical frame admitted when nothing else is pinned. Ack/replay/gap per §9.3; disconnect is not cancellation.
- `orchestration/run_manager.py`: port of the existing ack/replay/critical-retention behavior; one logical consumer per run; monotonic `seq`; ack cannot exceed produced cursor; duplicate/old ack safe; restart reconstructs terminal state from SQLite.
- `infrastructure/fs/logs.py`: redaction filter, bounded rotating files, run/job context, no raw prompts or PII; reuses the existing redaction semantics.
- Frontend: preserve `frontend/DESIGN.md`, tokens and accessibility. Show two workers independently with job identity, stage, elapsed, current question/review; group deduplicated questions by application and allow independent answers; final review shows exact current résumé, letter, answers and score with exactly **Submit Application** and **Revise Documents**; revision invalidates approval and re-uploads only affected artifacts; the submit action calls the read-only verification endpoint, never performs submission; no fake applied state.
- Electron (P06): `frontend/package.json` adds `electron` as a devDependency and a `build:electron` script; no React runtime dependency changes. Sandboxed renderer, `contextIsolation: true`, `nodeIntegration: false`, narrow preload IPC, navigation/`window.open` blocked, no remote content, backend spawned as a child process on a random loopback port, per-process session token; main owns backend lifecycle. `frontend/tests/electron.test.ts` statically asserts these invariants and the token plumbing; no display or packaged app is required. No application submission capability is added to preload, IPC or the renderer.

## Tests and acceptance

`tests/test_target_bootstrap.py`:

- `test_single_composition_root_constructs_injected_dependencies` — AC43.
- `test_no_service_locator_global_init_or_di_framework` — AC43.
- `test_resources_close_on_shutdown` — AC43.
- `test_single_settings_source_and_no_secret_in_repr` — AC47.

`tests/test_target_web_api.py`:

- `test_existing_routes_and_run_snapshot_fields_are_preserved` — AC41.
- `test_worker_and_application_fields_are_additive_only` — AC41.
- `test_stale_interrupt_returns_409_and_cancel_is_terminal` — AC41/AC42.
- `test_artifact_route_is_pdf_only_contained_and_no_store` — AC05.
- `test_session_token_required_for_mutations_when_configured` — AC37/P06.
- `test_submit_action_only_verifies_evidence` — AC37.
- `test_loopback_and_same_origin_guard_remain` — AC41.
- `test_preflight_reports_local_single_candidate_and_no_cloud` — AC01.

`tests/test_target_sse.py`:

- `test_internal_facts_translate_to_existing_six_kinds` — AC41.
- `test_state_is_committed_before_event` — AC41.
- `test_ack_cannot_exceed_cursor_and_duplicate_ack_is_safe` — AC42.
- `test_last_event_id_replay_and_gap_snapshot` — AC42.
- `test_disconnect_is_not_cancellation_and_critical_state_survives` — AC42.
- `test_application_outcome_or_worker_failure_does_not_close_stream` — AC42/§9.2 correction.
- `test_two_worker_pending_state_is_preserved_in_snapshot` — AC42.
- `test_critical_retention_and_oversized_single_frame_admission` — AC42.
- `test_no_external_broker_or_business_event_chain` — AC41.

`tests/test_target_logging.py`:

- `test_redaction_removes_secrets_and_pii` — AC49.
- `test_logs_are_bounded_rotating_and_have_run_job_context` — AC49.
- `test_no_raw_prompts_or_model_payloads` — AC49.

Frontend: `frontend/tests/Workers.test.tsx` (two workers, grouped questions, independent release), updated `Review.test.tsx` (exact docs/answers/score, exactly two actions, revision invalidates), `App.test.tsx` (application progress does not close the stream), `sse.test.ts` (ack/retry), `contracts.test.ts`/`drift.test.ts` (additive fields), `electron.test.ts` (isolation/token). Existing 112 tests remain the baseline.

## Rollback

Delete the target bootstrap/presentation/run-manager/logging files and the four backend tests; delete the new frontend files and revert the listed frontend modifications; remove the `session_token` field and Electron dependency/scripts. Legacy `presentation/composition.py` and `web_api.py` were never changed, so the running app reverts exactly. No real run or artifact is created.

## Quality gates

Backend:

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
```

Frontend (touched, mandatory):

```bash
cd frontend
npm run typecheck
npm run lint
npm test
npm run build
```

Gates 4–5 verify: one composition root, no second event bus, `done`/`error` remain run-terminal, no submit capability, token not logged, Electron isolation, and no live browser/backend launch in tests.

## Decision and acceptance coverage

| Decision | Acceptance | Exact planned evidence |
|---|---|---|
| A01 | AC01 | `test_target_web_api.py::test_preflight_reports_local_single_candidate_and_no_cloud` |
| A02 | AC02 | `test_architecture_target.py::test_component_dependency_direction_and_no_cycles`, extended to presentation/bootstrap |
| A03 | AC03 | Electron isolation tests; `test_target_bootstrap.py` |
| A04 | AC05 | `test_target_web_api.py::test_artifact_route_is_pdf_only_contained_and_no_store` |
| A11 | AC22 | `frontend/tests/Workers.test.tsx` |
| A15 | AC36, AC37 | `Review.test.tsx`; `test_target_web_api.py` submit/token tests |
| A18 | AC41, AC42 | `test_target_web_api.py`; `test_target_sse.py` |
| A19 | AC43 | `test_target_bootstrap.py` three tests |
| A22 | AC47 | `test_target_bootstrap.py::test_single_settings_source_and_no_secret_in_repr` |
| A24 | AC49 | `test_target_logging.py` three tests |
| A23 | AC48 | backend and frontend commands + independent reviews |
