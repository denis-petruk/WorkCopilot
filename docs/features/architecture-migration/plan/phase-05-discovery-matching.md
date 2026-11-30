# Phase 5 — Job identity, discovery and approved matching

**Status:** APPROVED at Gate 2 (2026-11-29); ready to execute after phases 2–4 PASS. **Depends on:** phases 2, 3, 4 PASS. **Owner:** phase coder; independent architecture/security reviewers.
**Approved design:** §5.3, §5.4, §2.3, §13 phase 5; ADR-13.
**Plan decisions:** PD-02 (scoring dependency injection), PD-03 (scraping adapter).

## Goal and approved decisions

Implement stable job identity and aliases, complete discovery with the approved expansion limits, and the `scoring-v1` qualification policy with A09 thresholds. The legacy matching/discovery path stays authoritative; the new path is exercised only by its own tests.

## Exact paths

Create:

- `src/job_automation/jobs/__init__.py`
- `src/job_automation/jobs/models.py`
- `src/job_automation/jobs/identity.py`
- `src/job_automation/jobs/discovery.py`
- `src/job_automation/jobs/ports.py`
- `src/job_automation/matching/__init__.py`
- `src/job_automation/matching/models.py`
- `src/job_automation/matching/policy.py`
- `src/job_automation/matching/service.py`
- `src/job_automation/infrastructure/scraping/__init__.py`
- `src/job_automation/infrastructure/scraping/jobspy.py`
- `tests/test_target_job_identity.py`
- `tests/test_target_discovery.py`
- `tests/test_target_matching.py`

Modify:

- `tests/test_architecture_target.py` (jobs/matching dependency rules)
- `docs/features/architecture-migration/acceptance-receipt.md`
- `docs/features/architecture-migration/receipts/phase-05.md`

Delete: none. `src/application/discovery.py`, `src/application/matching.py` and their tests are untouched.

## Contracts

- `jobs/models.py`: `Job`, `Compensation`, `JobAlias`, `SearchQuery`, `SkippedJob`, `NormalizedPosting`, `JobRequirements`; `JobIdentity`/`JobRecord`.
- `jobs/identity.py`: canonical URL normalization, content fingerprint `(company, title, location)`, stable `job_id`, alias construction; same vacancy across providers collapses, distinct openings in different locations remain distinct; Indeed link preferred when both exist.
- `jobs/ports.py`: `JobBoardScraper`, `JobRepository`.
- `jobs/discovery.py`: `discover_jobs(query, *, scraper, repository, policy) -> DiscoveryResult`. Order is fixed: fetch → normalize → dedupe/aliases → prior-terminal exclusion → rank. `SearchExpansionPolicy(max_passes=2, allow_geography_expansion=False, allow_seniority_leap=False)`; pass 1 aliases/adjacent titles, pass 2 related roles, at most one adjacent seniority level. No tailoring or LLM call occurs here.
- `matching/policy.py`: `ScoringV1` implementing `shared`-level `ScoringPolicy`; weights 40 required coverage / 30 required depth / 10 preferred / 10 seniority-scope / 10 recency; each component normalized `0..1`, half-up rounding to `0..100`; version string `scoring-v1`; A09 floors 0.50 coverage, 60 score, 2.0-year tolerance. Preferred absence is never a penalty.
- `matching/models.py`: `MatchReport`, `JobMatch`, `SkillGap`, `EvidenceRef` re-exported/owned per §5.4; `MatchReport` stores `candidate_revision` and `scoring_version`.
- `matching/service.py`: `qualify(candidate_snapshot, job, catalog) -> QualificationResult` composes the phase-2 pure resolver with `ScoringV1`; eligibility → coverage → score → decision; hard legal/licence/degree facts deterministic; unknown facts → `review`, never invented.
- `infrastructure/scraping/jobspy.py`: adapter implementing `JobBoardScraper`; no direct env reads (settings injected); no live network in tests.

## Tests and acceptance

`tests/test_target_job_identity.py`:

- `test_identity_is_stable_across_provider_aliases_and_url_change` — AC15.
- `test_distinct_openings_in_different_locations_are_not_collapsed` — AC15.
- `test_indeed_alias_is_preferred_when_both_links_exist` — AC13.
- `test_fingerprint_ignores_provider_specific_query_noise` — AC13.

`tests/test_target_discovery.py`:

- `test_discovery_completes_normalization_dedupe_eligibility_and_rank_before_tailoring` — AC13.
- `test_max_two_expansion_passes_no_geography_and_one_seniority_level` — AC14.
- `test_applied_and_skipped_excluded_before_llm_across_restart_and_candidate_update` — AC15.
- `test_scraper_port_is_substitutable_and_makes_no_live_call` — AC31 boundary.

`tests/test_target_matching.py`:

- `test_scoring_v1_component_weights_and_half_up_rounding` — AC18.
- `test_required_coverage_boundaries_0499_skip_050_continue` — AC17.
- `test_overall_score_boundaries_59_skip_60_qualify` — AC17.
- `test_experience_tolerance_boundaries_20_allowed_2001_skip` — AC16.
- `test_missing_individual_required_skill_is_a_gap_not_auto_skip` — AC17.
- `test_preferred_qualifications_only_add_upside` — AC18.
- `test_equivalence_grants_presence_but_not_years` — AC11.
- `test_overlapping_experience_is_not_double_counted` — AC11.
- `test_unknown_legal_fact_returns_review_and_is_not_invented` — AC16.
- `test_resolver_is_pure_and_makes_no_repository_or_model_call` — AC12.
- `test_candidate_revision_invalidates_matches_but_not_terminal_history` — AC09.
- `test_legacy_80_20_weights_are_not_reused` — AC18/ADR-13 regression.

## Rollback

Delete `src/job_automation/{jobs,matching}/`, `infrastructure/scraping/` and the three tests; revert the architecture-test additions. Legacy matching remains the production path and no `job_matches` row is written against real data.

## Quality gates

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
```

No frontend. Gates 4–5 verify: no implicit 80/20 reuse, exact boundary behavior, no geography/seniority leap, terminal exclusion before any LLM path, no live scraping, and no LLM import in jobs/matching.

## Decision and acceptance coverage

| Decision | Acceptance | Exact planned evidence |
|---|---|---|
| A05 | AC09 | `test_target_matching.py::test_candidate_revision_invalidates_matches_but_not_terminal_history` |
| A06 | AC10, AC11, AC12 | `test_target_matching.py` equivalence/overlap/purity tests; catalog tests from phase 2 |
| A07 | AC13, AC14 | `test_target_job_identity.py`; `test_target_discovery.py` discovery/expansion tests |
| A08 | AC15 | `test_target_job_identity.py` identity tests; `test_target_discovery.py::test_applied_and_skipped_excluded_before_llm_across_restart_and_candidate_update` |
| A09 | AC16, AC17, AC18 | `test_target_matching.py` boundary/weights tests |
| A13 | AC31 | `test_target_discovery.py::test_scraper_port_is_substitutable_and_makes_no_live_call` |
| A23 | AC48 | compile/pytest/Ruff + two independent reviews |
