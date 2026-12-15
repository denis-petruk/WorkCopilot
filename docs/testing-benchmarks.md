# Terminal benchmark and human evaluation

Offline tests use fixed synthetic responses and fake ports; live model comparisons run only when the operator explicitly starts them (`bench <suite> --live`; works only for `02-match`, `03-tailor`, `04-forms`, `16-extraction`, `benchmarks/runner.py:113`). See testing standards.

## Current prompts and suites (as of 2026-12-15)

| Prompt (version constant) | Source | Suite(s) |
|---|---|---|
| `resume-extraction-v11` | `infrastructure/llm/resume_parser.py` | intake tests (no bench suite) |
| `job-model-extract-v7` | `infrastructure/llm/job_inference.py` | `02-match`, `11-pipeline`, `16-extraction` |
| `tailoring-draft-v4` | `infrastructure/llm/tailoring.py` | `03-tailor` (floors: `brief_recall` 1.0, `bullets_kept` 0.85) |
| `form-answers-v3` | `infrastructure/llm/form_answers.py` | `04-forms`, `07-run` |
| `form-tool-v1` | `orchestration/form_graph.py` | `04-forms`, `07-run` |
| `form-open-writer-v1` | `infrastructure/llm/form_open_writer.py` | `04-forms`, `07-run` |
| `recommend-v1` | `infrastructure/llm/recommend.py` | `05-resolve` |
| `skills-propose-relations-v1` | `infrastructure/llm/skill_relation_proposer.py` | skill catalog tests |
| `factual-scorer-v1` (scorer, not a prompt) | `benchmarks/facts.py` | `02-match` (imported by `benchmarks/match.py`) |

Stages 35–36 (`04-forms`, `07-run`, `11-pipeline`): Stage 35 adds end-to-end `--no-submit` Greenhouse reach/fill scenarios (`reach_form >= 1`, `missing_answers == 0`, `0` submit clicks). Stage 36 adds multi-step login, missing-Keychain registration, MCP/IMAP email code verification, non-legal open/screening tool-calling cases, and legal/hard-PII protection checks in `04-forms` and `07-run` (`auth_route_accuracy == 1.0`, `hidden_password_fills == 0`, `missing_answers == 0`, `legal_override_rate == 0.0`, `secret_leaks == 0`, `calls_per_item <= 10`).

Stage 34 (`04-forms-v4`, `form-answers-v3`): the `04-forms` suite adds whole-page form answer metrics. `calls_per_page` ≤ 1.0 (one whole-page call per page), `option_validity` 1.0 (no value outside the field's options reaches the fill), `false_sponsorship_no` 0 (no negative sponsorship answer without a confirmed fact), `hard_pii_llm_exposure` 0, `false_missing_profile` 0 (profile-derivable fields are never left missing), and `pronoun_asks` at most 1 per form. The `04-forms` gate in `benchmarks/runner.py` requires all of these together with the stage-34 thresholds. The dataset cases are in `benchmarks/04-forms/tuning/cases-v1.json` and `benchmarks/04-forms/held-out/cases-v1.json`; the file name is unchanged.

Stage 31 phase 3: the `11-pipeline` suite (dataset `resume-v1`, scorer v2) adds resume metrics: `resume_accuracy` 1.0 (outcomes after a restart equal an uninterrupted run) and `repeated_calls_after_resume` 0 (no search, extraction or writer call is repeated). `05-resolve` and `04-forms` stay PASS.

Stage 31 phase 4 (`benchmarks/pipeline.py`, `tests/benchmarks/test_pipeline_resume_cases.py`):
- **Resume cases**: the 11-pipeline resume cases (tuning and held-out `resume-v1.json`) stop a run at each checkpoint (after tailor, doc review, final review, CAPTCHA) and resume it in a fresh process with the same run-state file. Each case expects the same outcomes as an uninterrupted run.
- **Honest per-process accounting**: every process counts its own extract, tailor and search calls as seen by the bench's fake world (these are the fake world's counters, not dispatched model calls). A resumed process is not measured as a delta against the fresh run, so resume rows report their real per-posting counts (`row["processes"]` holds the per-process counts). The main `calls_per_posting` summary excludes resume rows (`test_main_summary_excludes_resume_rows`); resume rows are checked against their own bound.
- **No-redo check**: a resumed process makes 0 search, extraction and tailor calls for a completed node (`repeated_calls_after_resume` 0). A fake row that repeats an extraction fails the check (`test_no_redo_check_fails_when_a_call_repeats`).
- **Budget bound**: the resume `calls_per_posting` must be `<= MAX_CALLS_PER_POSTING` (2, the `max_calls_per_posting` gate), per owner decision P4-F6 option b. The earlier bound "not above the fresh-run mean" is retired.
- The operator check (live run, Ctrl-C, `run --resume`) is not a bench case; it stays pending (local, owner).

Stage 31 phase 2: the `07-run` suite uses dataset `07-run-v3` (scorer `07-run-v2`). Its gated cases (tuning and held-out `gated-v1.json`) run through the gated `TailoringService` path and the graph with a scripted interrupt handler: gate passed then approve (applied), gate parked on `DOCS:gap_admission`, owner revise once then approve, final review changes then submit. The suite asserts route and call budget per case (`tests/benchmarks/test_run_gated_cases.py`). `04-forms` checks CAPTCHA recall and resume correctness on the form pause/resume path.

`python -m job_automation bench all --update-docs` runs the 7 offline suites (`02-match`, `03-tailor`, `04-forms`, `05-resolve`, `07-run`, `11-pipeline`, `16-extraction`) and overwrites `benchmarks/metrics_latest.csv`, `benchmarks/README.md` and the SVG charts. `bench charts` also rebuilds `benchmarks/README.md` and `benchmarks/metrics_latest.csv` from each suite's `results.json` (runs no suite, appends no history row). `--save-dir` already writes per-run JSON with the commit SHA and a dirty flag, and `--compare A B` compares two saved runs (`benchmarks/runner.py`). The append-only `benchmarks/history.csv` keeps one row per suite run with `--update-docs` on a `stage-*` branch or with `--ticket` (off a ticket branch, e.g. on `main`, `--update-docs` refreshes the README, CSV and charts and appends no row; date, ticket, commit, suite, prompt versions, accuracy, calls/item, det. share, p50, passed), so per-ticket numbers compare without reruns. Record the application revision and whether the checkout has local changes with each result.

## Cases and measurements

- Version synthetic résumés, postings and form pages with human-reviewed facts and expected actions. Separate tuning and held-out sets. Compare versions on identical held-out cases, keep them out of tuning, and keep reference answers outside all worker inputs, including repair prompts.
- Score both extractors against source facts. Accept equivalent wording. Count missing, changed and invented facts and misclassified requirements. Preserve genuine uncertainty. Use the preferred default for relevant qualifications with unstated priority.
- Track first-pass and post-repair accuracy separately. Invalid job-requirements output gets one targeted repair. Valid uncertainty gets none. A factually wrong output that passes validation still fails factual evaluation. Verify invalid final results cause a run-only skip with a reason and no valid cache entry. Valid cache hits incur zero extraction calls.
- Matching cases check both full-precision scores and routing at 50%, 59.6% and 60%, including unknown and failed eligibility. Tailoring cases evaluate evidence and human preference; the 03-tailor pass rule also requires `render_structure` 1.0 (synthetic render cases for skill groups, certifications, languages, status highlights and locations, added in stage 25). An unsupported claim is a benchmark error even when review is off. The `03-tailor` document-gate metrics (`A10-R30`) are `hard_flag_recall` (floor 1.0), `false_hard_flag_rate` (floor 0.0) and `max_calls_per_posting` (at most 2 gate and writer calls per posting).
- `11-pipeline` (stage 28) runs whole batches through `run_pipeline` with fake ports. Case keys: `candidate.years` (total years; defaults to the largest skill year) and `candidate.education` (`[{"credential", "expected"}]`, default `[]`); a posting may carry a `match` block of dotted `match.json` paths (`years.status`, `degree.status`, `matched`, `missing`) that count toward `route`. `tailored_index` is the labelled tailored posting and is scored as `rank_accuracy` (share of rank cases where that posting is tailored; gate 1.0 held-out). Stage 28 results: accuracy 1.0, `rank_accuracy` 1.0, calls per posting 1.147 on the new history row (the rise comes only from the new two-posting rank batches); the pre-existing held-out cases stay at 0.9048, pinned by `test_existing_cases_calls_unchanged`. Scheme comparison (W0 0.6, W1 0.6, W2 0.8, W3 1.0, W4 1.0 on both splits) runs through `run_benchmark(split, scheme=...)`; the default is W3. The docs-park case (`A10-R30`) checks that a hard flag surviving the gate revision parks the posting before the form, so route accuracy stays 1.0 with no browser opened.
- Form cases judge the resolver answer and Python’s observed field value, verified corrections, optional blanks, continue/park/skip decision, and every required ERROR and explanation. Include a page with both missing facts and an ERROR. Exercise the [run transitions](workflow.md) using synthetic pages.
- Keep a local trace of case and dataset revision, model/version and settings, prompt and schema revisions, workflow/validator version, attempts, actual model calls, elapsed runtime, outcomes and human ratings. Separate retries, cache hits and first attempts. Use synthetic data and keep run outputs outside Git.
- **Target, not implemented:** show anonymous A/B outputs side by side in the terminal with the same synthetic source. Record A better, B better, tie or both unacceptable before revealing identities, versions, accuracy, call counts and runtime. Future comparisons use the saved baseline.

## Delivery and owner check
See delivery queue and [history](history.md).

## Gates G1–G5
Run from the project root with the project virtual environment (Python 3.13):
- **G1**: `.venv/bin/python -m compileall -q src tests`
- **G2**: `.venv/bin/python -m pytest -q --tb=short -p no:cacheprovider` (must collect more than 0 tests; gate floor 740+ passed; 1,564 collected as of 2026-12-15)
- **G3**: `.venv/bin/ruff check src tests` and `.venv/bin/python -m mypy --config-file pyproject.toml --no-incremental src tests`
- **Bench and charts**: `.venv/bin/python -m job_automation bench all --update-docs` (7 of 7 offline benchmark suites PASS; refreshes `benchmarks/README.md`, `benchmarks/metrics_latest.csv`, and `benchmarks/charts/*.svg`)
- **G4+G5**: fresh-context review of the diff against the review standard and the acceptance tests

Each implementation step runs G1–G3 on the touched paths and tests. The full suite and the bench run once in the final verification. A passing suite is not rerun when no file changed.

## Test quality rules
- **Strict TDD (test first, never retrofit)**: write the failing test first and confirm it fails for the right reason before implementing the feature or fix. Never adjust, weaken, or rewrite a test just to make a failing implementation pass.
- **Changing or deleting tests**: change an existing test only when the behaviour it checks was intentionally changed. Delete a test only when its subject no longer exists in the code. Record each change and its reason in the commit message or the changelog.
- **Black-box first**: define acceptance and integration test contracts before writing the plan, and verify conformance in the final verification.
- **Mutation mindset on core logic**: tests must assert observable outputs and state transitions, so that flipping a key branch condition (`>` vs `<`, `and` vs `or`, a missing check) breaks at least one test. Never write tautological mocks that only assert a mock was called.
- **Document every change**: each feature or fix updates the changelog (what changed, why, how verified). When prompts or benchmarked stages change, refresh the benchmark README and the charts.
