# Phase 6 — TailoringGraph, quality and documents

**Status:** APPROVED at Gate 2 (2026-11-29); ready to execute after phases 4–5 PASS. **Depends on:** phases 4–5 PASS. **Owner:** phase coder; independent architecture/security reviewers.
**Approved design:** §5.5, §6.1–§6.2, §13 phase 6; AC19–AC21, AC27–AC28, AC36.
**Plan decisions:** PD-11 (LLM port contracts).

## Goal and approved decisions

Build the first of exactly two graph types: `TailoringGraph` produces one draft (delta + cover letter) from one LLM request, validates both documents, performs at most one targeted repair, renders a one-page ATS PDF and a cover letter, and ends `READY` without any approval interrupt. Artifacts are content-addressed and stored outside the checkout.

## Exact paths

Create:

- `src/job_automation/tailoring/__init__.py`
- `src/job_automation/tailoring/models.py`
- `src/job_automation/tailoring/quality.py`
- `src/job_automation/tailoring/graph.py`
- `src/job_automation/tailoring/service.py`
- `src/job_automation/tailoring/ports.py`
- `src/job_automation/infrastructure/render/__init__.py`
- `src/job_automation/infrastructure/render/reportlab.py`
- `tests/test_target_tailoring.py`
- `tests/test_target_tailoring_graph.py`
- `tests/test_target_tailoring_render.py`
- `tests/test_target_quality_parity.py`

Modify:

- `tests/test_architecture_target.py` (tailoring dependency rules)
- `docs/features/architecture-migration/acceptance-receipt.md`
- `docs/features/architecture-migration/receipts/phase-06.md`

Delete: none. Legacy `src/domain/tailoring.py`, `src/application/tailoring.py` and the legacy renderer stay untouched and authoritative.

## Contracts

- `tailoring/models.py`: `TailoringDraft`, `TailoringDelta`, `CoverLetter`, `TailoredResume`, `QualityReport`, `RevisionInstruction`, `ApplicationPackage`; `scoring_version` and `candidate_revision` carried for traceability.
- `tailoring/ports.py`: `DocumentRenderer`, `ArtifactRepository`, and a `TailoringLLMPort` alias of `shared.llm.LLMPort`. No infrastructure imports.
- `tailoring/quality.py`: the existing eight metrics in canonical order — `truthfulness`, `evidence_coverage`, `metric_density`, `jd_term_coverage`, `term_discipline`, `ats_text_ratio`, `cliche_free`, `section_completeness` — with the legacy hard/soft floors and exact `MetricBand.passed` semantics. Pure, 0 tokens, no renderer default may reinsert non-selected evidence.
- `tailoring/graph.py`: `TailoringState(run_id, application_id, job_id, candidate_revision, attempt, repair_budget, delta_id, quality_id, artifact_ids, failure)`; nodes `select_evidence → generate_draft → validate_documents → (repair_targeted → validate_documents)* → render_verify | skip_with_reason`; `revise_targeted` re-enters validation. Native `StateGraph` + `InMemorySaver`; `thread_id = tailoring:{application_id}:{attempt}`; no interrupt; no Candidate/Job payloads, browser handles, secrets or model history in state.
- `tailoring/service.py`: `prepare(context)` and `revise(package, instruction)`. One initial LLM request returns both documents; one automatic targeted repair only; both validated after repair; hard failure → `SKIPPED` with reason; letter always produced; revision replaces only affected artifacts atomically and invalidates prior approval.
- `infrastructure/render/reportlab.py`: `ReportLabPdfRenderer` implements `DocumentRenderer`; one-page ATS PDF + letter; PDF text roundtrip; atomic write; no default content beyond the supplied selected evidence. Settings/paths injected; no env reads.

## Tests and acceptance

`tests/test_target_tailoring.py`:

- `test_single_draft_call_returns_delta_and_letter_without_candidate_mutation` — AC19.
- `test_factual_validation_of_both_documents_rejects_fabrication` — AC20.
- `test_one_targeted_repair_then_hard_failure_skips_with_reason` — AC20.
- `test_cover_letter_is_always_produced` — AC21.
- `test_no_approval_interrupt_before_final_review` — AC36.
- `test_revision_replaces_only_affected_artifacts_and_invalidates_approval` — AC36.

`tests/test_target_tailoring_graph.py`:

- `test_graph_has_expected_nodes_and_conditional_repair_loop` — AC27/AC28.
- `test_state_contains_only_ids_revisions_and_result_ids` — AC28.
- `test_repair_budget_is_one_and_replay_has_no_side_effects` — AC28.
- `test_thread_id_is_unique_per_application_and_attempt` — AC27.
- `test_graph_uses_inmemory_saver_and_no_checkpoint_database` — AC27.

`tests/test_target_tailoring_render.py`:

- `test_one_page_ats_pdf_and_letter_text_roundtrip` — AC21.
- `test_renderer_uses_only_selected_evidence` — AC21.
- `test_artifacts_written_atomically_outside_checkout` — AC05.
- `test_letter_rendered_even_when_optional` — AC21.

`tests/test_target_quality_parity.py`:

- `test_eight_metric_names_floors_and_order_match_legacy` — AC20.
- `test_quality_report_parity_on_fixed_fixtures` — AC20/AC21 (imports the legacy model in a test only; target production code does not).

## Rollback

Delete `tailoring/` and `infrastructure/render/` plus the four tests; revert phase-6 architecture-test and receipt rows. Legacy tailoring and rendering remain the production path; no document is written to a real output directory (tests use `tmp_path`).

## Quality gates

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
```

No frontend. Gates 4–5 verify: exactly one draft call and at most one repair, no candidate mutation, no unselected evidence in output, no secret/payload in graph state, atomic artifact writes, and no real LLM/Ollama call.

## Decision and acceptance coverage

| Decision | Acceptance | Exact planned evidence |
|---|---|---|
| A04 | AC05 | `test_target_tailoring_render.py::test_artifacts_written_atomically_outside_checkout` |
| A10 | AC19, AC20, AC21 | `test_target_tailoring.py` draft/validation tests; `test_target_tailoring_render.py`; `test_target_quality_parity.py` |
| A12 | AC27, AC28 | `test_target_tailoring_graph.py` five tests |
| A15 | AC36 | `test_target_tailoring.py::test_no_approval_interrupt_before_final_review`, `::test_revision_replaces_only_affected_artifacts_and_invalidates_approval` |
| A23 | AC48 | compile/pytest/Ruff + two independent reviews |
