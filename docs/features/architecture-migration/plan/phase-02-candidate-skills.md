# Phase 2 — Candidate and skill domain contracts

**Status:** APPROVED at Gate 2 (2026-11-29); ready to execute after phase 1 PASS. **Depends on:** phase 1 PASS. **Owner:** phase coder; independent architecture/security reviewers.
**Approved design:** §4.1, §5.1, §5.2, §5.3, §13 phase 2.
**Plan decisions:** PD-01, PD-02.

## Goal and approved decisions

Create the target Candidate and skills domain with stable identities, an explicit re-extraction merge and a pure qualification resolver. No legacy module changes and no shim: the target schema intentionally differs from the legacy model, so re-exporting it would break the preserved baseline (PD-01).

## Exact paths

Create:

- `src/job_automation/shared/__init__.py`
- `src/job_automation/shared/ids.py`
- `src/job_automation/shared/errors.py`
- `src/job_automation/shared/events.py`
- `src/job_automation/skills/__init__.py`
- `src/job_automation/skills/models.py`
- `src/job_automation/skills/catalog.py`
- `src/job_automation/skills/resolver.py`
- `src/job_automation/skills/ports.py`
- `src/job_automation/candidate/__init__.py`
- `src/job_automation/candidate/models.py`
- `src/job_automation/candidate/merge.py`
- `src/job_automation/candidate/extraction.py`
- `src/job_automation/candidate/ports.py`
- `src/job_automation/candidate/service.py`
- `tests/test_target_candidate.py`
- `tests/test_target_skills.py`

Modify:

- `tests/test_architecture_target.py` (add component/cycle/IO rules)
- `docs/features/architecture-migration/acceptance-receipt.md` (phase-2 rows)
- `docs/features/architecture-migration/receipts/phase-02.md`

Delete: none. Legacy `src/domain/candidate.py` and all legacy tests are untouched.

## Contracts

- `shared/ids.py`: `CandidateId`, `JobId`, `ApplicationId`, `RunId`, `RequestId`; `stable_id(prefix, *parts, occurrence=0) -> str` using a content hash plus a deterministic occurrence suffix; IDs are never reused for different facts.
- `shared/errors.py`: `DomainError`, `ValidationError`, `RevisionConflict`, `NotFound`, `PolicyViolation`.
- `shared/events.py`: `ApplicationState`, `TerminalState` and `DomainEvent` exactly as §5.1 (`contract_version=2`, payload dict). No publisher yet.
- `skills/models.py`: `Skill`, `CandidateSkill`, `SkillRelation`, `SkillExperience`, `SkillRelationType`, `SkillCatalogSnapshot`, `QualificationInput`, `QualificationResult`, `SkillGap`, `EvidenceRef`, `QualificationCandidateSnapshot` and `JobRequirements`.
- `skills/catalog.py`: seed catalog, alias/normalization (including `ML` → `machine learning`), relation validation (no self-edge, no cycle, approved/provenance required). No arbitrary relation persistence.
- `skills/resolver.py`: `resolve_qualification(input, *, policy: ScoringPolicy) -> QualificationResult`. Pure: no repository, LLM, clock, disk or network. Equivalence/parent inheritance grant presence only; `related` never grants possession; overlapping experience intervals merge once; a missing individual required skill becomes a gap and never a user question.
- `skills/ports.py`: `ScoringPolicy(Protocol)` with `version: str` and `score(facts: ScoringFacts) -> int`; `SkillRepository(Protocol)`.
- `candidate/models.py`: `Candidate` exactly as §5.2 (`candidate_id: Literal[1]`, `schema_version: Literal[2]`), `Employment` owning `positions`, direct `projects`/`achievements`, `CandidateSkill`/`SkillExperience` imported from skills, `LearnedFieldAnswer`, explicit legal facts.
- `candidate/merge.py`: `CandidateMergeService.merge(existing, extracted) -> MergeResult` preserving stable IDs, projects, achievements, positions and learned answers; conflicts reported, never overwritten. Interests replacement is explicit and replaces only interests.
- `candidate/ports.py`: `CandidateRepository` (`load_active`, `save(expected_revision)`, `import_legacy`), `ResumeParser`.
- `candidate/service.py`: load/update/extract-and-merge use cases with bounded conflict handling; no framework imports.
- `candidate/extraction.py`: parser output → target Candidate mapping; consumes the port only, no LLM adapter yet.

Imports allowed: `shared`, stdlib, Pydantic; `skills` may import `shared` and must not import `candidate`; `candidate` may import `skills` public models. No LangGraph, SQL, FastAPI, browser, keychain or filesystem in these modules.

## Tests and acceptance

`tests/test_target_candidate.py`:

- `test_candidate_schema_v2_has_employment_positions_and_direct_collections` — AC07.
- `test_single_candidate_id_literal` — AC01.
- `test_stable_ids_survive_revised_master_and_never_reuse` — AC06.
- `test_merge_preserves_projects_achievements_positions_and_learned_answers` — AC06.
- `test_merge_reports_conflicts_without_overwriting_approved_facts` — AC08.
- `test_interests_update_replaces_only_interests` — AC09.
- `test_legacy_shaped_profile_maps_without_losing_explicit_legal_facts` — AC06/AC34 boundary (no inference).

`tests/test_target_skills.py`:

- `test_catalog_normalizes_aliases_and_ml_abbreviation` — AC10.
- `test_catalog_rejects_self_edges_cycles_and_unapproved_relations` — AC10.
- `test_equivalence_and_justified_parent_inheritance_grant_presence_only` — AC11.
- `test_related_skill_never_establishes_possession` — AC11.
- `test_dated_experience_merges_overlapping_intervals_once` — AC11.
- `test_missing_required_skill_is_a_gap_and_never_a_question` — AC12.
- `test_resolver_is_deterministic_read_only_and_accepts_explicit_policy` — AC12; fake policy only, no `scoring-v1` yet.

`tests/test_architecture_target.py` additions:

- `test_component_dependency_direction_and_no_cycles` — candidate→skills/shared; skills must not import candidate; no cycles; AC02.
- `test_domain_modules_have_no_framework_or_io_imports` — no `sqlite3`, `fastapi`, `langgraph`, `playwright`, `keyring`, `Path.read_text`, network in target domain modules; AC02.

## Rollback

Delete `src/job_automation/{shared,skills,candidate}/` and the two new tests; revert the architecture-test additions and phase-2 receipt rows. Legacy behavior is unchanged because no legacy file was touched.

## Quality gates

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
```

No frontend. Gates 4–5 verify: no candidate→skills cycle, no hidden IO/LLM call in the resolver, no inferred legal/protected fact, no PII in fixtures, and no shim added against PD-01.

## Decision and acceptance coverage

| Decision | Acceptance | Exact planned evidence |
|---|---|---|
| A01 | AC01 | `test_target_candidate.py::test_single_candidate_id_literal` |
| A02 | AC02 | `test_architecture_target.py::test_component_dependency_direction_and_no_cycles`, `::test_domain_modules_have_no_framework_or_io_imports` |
| A05 | AC06, AC07, AC08, AC09 | `test_target_candidate.py::test_stable_ids_survive_revised_master_and_never_reuse`, `::test_candidate_schema_v2_has_employment_positions_and_direct_collections`, `::test_merge_reports_conflicts_without_overwriting_approved_facts`, `::test_interests_update_replaces_only_interests` |
| A06 | AC10, AC11, AC12 | `test_target_skills.py` six catalog/resolver tests |
| A23 | AC48 | compile/pytest/Ruff + two independent reviews |
