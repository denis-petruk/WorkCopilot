# Phase 7 — ApplicationGraph, blockers, safe tools, workers and batch

**Status:** APPROVED at Gate 2 (2026-11-29); ready to execute after phases 3, 5 and 6 PASS. **Depends on:** phases 3, 5, 6 PASS. **Owner:** phase coder; independent architecture/security reviewers.
**Approved design:** §5.6, §6.3–§6.4, §7, §10.2, §13 phase 7; ADR-06, ADR-07, ADR-10.
**Plan decisions:** PD-10 (`AccountAuthPort`).

## Goal and approved decisions

Build `ApplicationGraph`, the central `BlockerPolicy`, the allowlisted ToolNode fallback, two Application Workers with a bounded ready queue and the synchronized `BatchCoordinator`. No application is submitted: `SUBMIT` verifies read-only evidence. Legacy form filling remains the production path; this phase is exercised only by fake ATS and fakes.

## Exact paths

Create:

- `src/job_automation/applications/__init__.py`
- `src/job_automation/applications/models.py`
- `src/job_automation/applications/policy.py`
- `src/job_automation/applications/graph.py`
- `src/job_automation/applications/batch.py`
- `src/job_automation/applications/service.py`
- `src/job_automation/applications/ports.py`
- `src/job_automation/orchestration/__init__.py`
- `src/job_automation/orchestration/ports.py`
- `src/job_automation/orchestration/queue.py`
- `src/job_automation/orchestration/graphs.py`
- `src/job_automation/orchestration/coordinator.py`
- `src/job_automation/infrastructure/browser/__init__.py`
- `src/job_automation/infrastructure/browser/playwright.py`
- `src/job_automation/infrastructure/browser/mcp_server.py`
- `src/job_automation/infrastructure/browser/factory.py`
- `src/job_automation/infrastructure/mail/__init__.py`
- `src/job_automation/infrastructure/mail/gmail.py`
- `src/job_automation/infrastructure/mail/icloud.py`
- `tests/test_target_blockers.py`
- `tests/test_target_application_graph.py`
- `tests/test_target_batch.py`
- `tests/test_target_worker_queue.py`
- `tests/test_target_application_ports.py`
- `tests/test_target_attempts.py`

Modify:

- `tests/test_architecture_target.py` (applications/orchestration rules; auth-port allowance)
- `docs/features/architecture-migration/acceptance-receipt.md`
- `docs/features/architecture-migration/receipts/phase-07.md`

Delete: none. Legacy `src/application/form_filler.py`, `src/application/orchestrator.py`, browser and mail adapters stay untouched.

## Contracts

- `applications/models.py`: `FormField`, `FieldAnswer`, `FormFillPlan`, `ProfileFieldPrompt`, `Application`, `FormFillOutcome`, `RetryPolicy`, `SiteCredential`, `Review`, `Approval`, `SubmissionEvidence`, `RevisionInstruction`. State names from `shared.ApplicationState`.
- `applications/policy.py`: pure table-driven `BlockerPolicy.decide(situation, facts) -> BlockerDecision` over `CONTINUE/RETRY/ASK_USER/SKIP_JOB/REQUIRE_APPROVAL`. Covers hard PII, unknown required facts, work authorization, EEO, referrals/obligations, auth/MFA, CAPTCHA, payment, video, assessments, extra documents, transient failure, unknown UI, final review, ambiguous submit and unrecoverable blocker. No browser or LLM may authorize an action.
- `applications/ports.py`:
  - `BrowserPort` exactly §5.6 — **no** submit, click-final, evaluate-JS or shell method; `verify_submission_evidence()` only reads.
  - `AccountAuthPort` (PD-10) with `sign_in`, `create_account`, `submit_verification_code`, `open_verification_link`, `capture_login`; callable only while `BlockerPolicy` is handling an auth screen, on the auth origin, for the owner's authorized account. It is not application submission.
  - `CredentialStore`, `VerificationEmailReader`, `EmailMcpProvisioner`, `ApplicationRepository`, `ArtifactRepository`.
- `applications/graph.py`: `ApplicationGraph` as §6.3. State holds identifiers, revisions, question/answer IDs, blocker decisions and result IDs only. ToolNode allowlist: `open_job`, `extract_fields`, `fill_field`, `upload_file`, `advance_step`, `validation_errors`, `detect_blocker`; max 3 steps per inspection; progress signature required. Interrupts: `configure_email_mcp`, `collect_single_field`, `approve_review_job`, `review_submission` with exactly `SUBMIT`/`REVISE`; stale token → typed conflict; `SUBMIT` verifies evidence and never clicks; `REVISE` invalidates approval. `thread_id = application:{application_id}:{attempt}`; `InMemorySaver`.
- `applications/batch.py`: `BatchCoordinator` implements §7.2 exactly — membership snapshot of active workers, one gateway call per non-empty round, `NEXT_ROUND` for late joiners, removed blocked/done/cancelled/failed members, bounded round timeout, no timer micro-batch or busy poll, answers keyed `(application_id, field_id)`, reusable facts committed once via Candidate CAS and broadcast, job-local answers retained locally, stale/duplicate/unknown IDs rejected.
- `orchestration/queue.py`: bounded ready queue, reservations, dynamic remaining target; `orchestration/coordinator.py`: one coordinator, at most two Application Workers, two tailoring workers, rolling refill, independent release. No REST/FastAPI imports.
- `infrastructure/browser/playwright.py`: one Chromium process, one isolated `BrowserContext` per active application; no submit/click-final/evaluate; `mcp_server.py` exposes exactly five browser tools; `factory.py` constructs the driver.
- `infrastructure/mail/gmail.py`, `icloud.py`: read-only search/read, sender/domain binding, no iCloud writes, no OTP persisted or logged.

## Tests and acceptance

`tests/test_target_blockers.py`:

- `test_policy_table_routes_all_five_actions` — AC32.
- `test_hard_pii_never_reaches_llm_and_is_only_persisted_when_owner_supplies_reusable_fact` — AC34.
- `test_work_authorization_and_sponsorship_are_separate_and_country_scoped` — AC34.
- `test_eeo_uses_explicit_value_or_decline_and_never_infers` — AC34.
- `test_payment_identity_verification_video_skip_and_assessment_asks_user` — AC35.
- `test_captcha_is_human_only_and_unknown_ui_is_bounded` — AC32/AC35.

`tests/test_target_application_graph.py`:

- `test_graph_nodes_conditional_loops_and_four_interrupts` — AC27/AC28.
- `test_state_contains_no_payloads_handles_secrets_or_model_history` — AC28.
- `test_deterministic_fill_and_allowlisted_toolnode_budget` — AC29.
- `test_replay_does_not_duplicate_upload_or_external_side_effect` — AC28.
- `test_stale_resume_token_is_rejected` — AC28.
- `test_review_shows_current_documents_answers_score_and_exactly_submit_or_revise` — AC36.
- `test_submit_verifies_evidence_without_clicking` — AC37.
- `test_revision_updates_affected_artifacts_and_invalidates_approval` — AC36.
- `test_skip_cleanup_removes_only_generated_resume_and_releases_slot` — AC38.
- `test_terminal_job_never_reaches_tailoring` — AC15.

`tests/test_target_batch.py`:

- `test_one_shared_call_per_non_empty_round` — AC23.
- `test_empty_or_no_question_round_makes_no_call` — AC23.
- `test_liveness_matrix_no_deadlock[empty|one_done|one_blocked|both_blocked|cancelled|failed|new_member|timeout|repeated_round]` — AC24.
- `test_new_member_joins_next_round_only` — AC24.
- `test_reusable_question_dedupe_commit_once_and_independent_release` — AC25.
- `test_stale_duplicate_unknown_and_invalid_answers_rejected` — AC08/AC25.
- `test_application_priority_precedes_tailoring_in_shared_gateway` — AC30.

`tests/test_target_worker_queue.py`:

- `test_two_application_workers_one_context_each` — AC22.
- `test_goal_counts_confirmed_submissions_not_processed_jobs` — AC26.
- `test_reservation_shrinks_and_ambiguous_submission_keeps_slot` — AC26.
- `test_skip_releases_slot_and_pulls_next_ranked_job` — AC26.
- `test_two_tailoring_workers_and_bounded_ready_queue` — AC22.

`tests/test_target_application_ports.py`:

- `test_browser_port_has_no_submit_click_evaluate_or_shell` — AC37.
- `test_account_auth_port_is_limited_to_auth_screens_and_explicit_approval` — AC33/PD-10.
- `test_mail_readers_are_read_only_and_bind_sender_domain` — AC33.
- `test_no_otp_or_secret_in_state_logs_or_prompts` — AC33.
- `test_browser_mcp_exposes_five_tools_without_submit` — AC29/AC37.
- `test_credentials_are_keychain_references_only` — AC46.

`tests/test_target_attempts.py`:

- `test_ambiguous_submit_persists_attempt_marker_and_reservation_before_side_effect` — AC44.
- `test_no_blind_retry_after_unknown_submission` — AC44.
- `test_restart_does_not_resume_browser_or_graph_state` — AC45.
- `test_interrupted_run_is_distinct_from_skipped_and_applied` — AC45.

All browser/mail interactions use `tests/support/fake_ats.py`-style fakes; no Chromium, network, mailbox or Keychain access.

## Rollback

Delete `applications/`, `orchestration/{ports,queue,graphs,coordinator}.py`, `infrastructure/{browser,mail}/` and the six tests; revert architecture-test and receipt rows. Legacy form filling remains authoritative; no browser profile, credential, email or application row is created outside `tmp_path`.

## Quality gates

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
```

No frontend. Gates 4–5 verify: no submit capability (including auth-port separation), no hard PII to LLM, no secret/OTP in state/logs, batch liveness, quota/reservation correctness, and no live side effect.

## Decision and acceptance coverage

| Decision | Acceptance | Exact planned evidence |
|---|---|---|
| A05 | AC08 | `test_target_batch.py::test_stale_duplicate_unknown_and_invalid_answers_rejected` |
| A08, A16 | AC15, AC38 | `test_target_application_graph.py::test_terminal_job_never_reaches_tailoring`, `::test_skip_cleanup_removes_only_generated_resume_and_releases_slot` |
| A11 | AC22–AC26 | `test_target_batch.py`; `test_target_worker_queue.py` |
| A12 | AC27–AC29 | `test_target_application_graph.py` graph tests |
| A13 | AC30 | `test_target_batch.py::test_application_priority_precedes_tailoring_in_shared_gateway` |
| A14 | AC32–AC35 | `test_target_blockers.py`; `test_target_application_ports.py` |
| A15 | AC36, AC37 | graph review tests; browser-port no-submit test |
| A20 | AC44, AC45 | `test_target_attempts.py` |
| A21 | AC46 | `test_target_application_ports.py::test_credentials_are_keychain_references_only` |
| A23 | AC48 | compile/pytest/Ruff + two independent reviews |
