# Delivery history (stages 01–36 and live audits)
Folded from earlier feature folders; keep only decisions, deviations, and audit checkpoints here. For live-run cascade analysis and current onboarding, see [project-status.md](./project-status.md) and [CHANGELOG.md](../CHANGELOG.md).

## Current state (2026-12-15)
- **Delivered through Stage 36b (`stage-36-site-login-and-mcp-mail` / PR #52):** `1,564` offline tests passing, `7/7` offline benchmark suites PASS, `ruff` + strict `mypy` clean. Stages 32–36b added `JOB_AGENT_APP_DATA_ROOT` isolation, Run-2 safety/crash/redaction hardening (`fix-r2`), stable form DOM IDs + `aria-labelledby` + `react-select` dropdowns (`33`), whole-page form answers + profile validation (`34`), `--form-site` + `--no-submit` + `hard_years`/gate fixes (`35`), multi-step visible-only auth + Keychain + MCP/IMAP mail + bounded `LangGraphFormToolLoop` (`36`), and hybrid-workflow docs sync (`36b`).
- **Live Run 3 Audit (2026-12-15):** Verified startup preflight (`R2-F12`), zero-secret/PII JSONL traces (`R2-F7`), clean form exit (`R2-F8`), `site=<kind>` display (`R2-F18`), and code-only invalid profile errors (`CR1-12`). Uncovered `R3-F1`–`R3-F23` across intake budget/parsing/truthfulness, `grnh.se` classification, `1.2 years` `.min_months` matching, JD extraction (`sponsorship` hallucination & missed skills), tailoring/PDF rendering, and external ATS cookie/navigation handling.
- **Active recovery queue (`decisions.md` `R3-D1`–`R3-D6`):** Stages `37 → 38 → 39 → 40 → 41 → Live Run 4`, followed by Stage `42` (`history.csv` hygiene + `BlockerPolicy`).

## State on 2026-12-12 (historical)
- `main` @ `7b0af94` (PR #42, stage 31b). Stages 19–22 and 24–31 are merged; owner operator checks (live Ollama, browser, Ctrl-C and `run --resume`) are pending.
- Works: `python -m job_automation` terminal app and `run` (search → JD → extract → match → rank → tailor → document gate → form → final review → resolve) as one LangGraph graph with `run --resume`; 7 offline bench suites PASS.
- Live runs on 2026-12-12 showed tailoring and matching regressions (run-1 audit); tickets 24–31 addressed them. The stage 23 live prompt sweep is still pending.

### Decisions 2026-12-12
- Run-1 audit done; ticket queue 24–31: 24 docs-in-repo, 25 renderer, 26 skill catalog, 27 extraction v7, 28 matching, 29 writer brief, 30 document gate, 31 langgraph-run.
- D1: the run becomes a LangGraph graph (`A12-R24`, ticket 31, resume via `SqliteSaver` in private `run-state.db`). `A25`: LangChain-first. Desktop shell and API (FastAPI, REST/SSE, EventBus, Electron) dropped to possible improvements.
- Stage 22 (Patchright) was merged later.
- Known inconsistency: a CHANGELOG entry says the "intake ready" gate was removed, but `select_evidence` still raises `tailoring:candidate_not_ready` (`tailoring/documents.py:379-380`). The fix belongs to ticket 24 (the CHANGELOG lives in `job_automation`).

## stage-01-extraction-baseline
- Shipped: synthetic extraction benchmark (`extraction_benchmark*.py`, packaged `tuning-v1.json` / `held-out-v1.json`), blind A/B rating CLI, `quick_test.py` menu 11 and `--check-stage-01`; `ollama_reasoning` setting (default False).
- Contract: benchmark runs only on explicit owner invocation; results saved outside Git (POSIX 0700/0600, no-follow); reference answers never reach the model.
- Contract: `resume_parser.py` and `job_inference.py` untouched. Counting: pre-inference rejection = 0 calls, résumé retry = 2, job extractor = 1 per admitted input.
- Status: 5/5 gates PASS (446 offline tests, ruff, mypy 69 files); earlier G4/G5 blockers fixed in step-04 fix-back.
- Gap: no saved Stage 01 baseline record; Stage 02 benchmark compares against "n/a".
- Open operator checks: live baseline (menu 11 or `extraction_benchmark_cli compare`); private-input check (menu 1 + 10, two settings); finalization/commit not recorded as done.

## stage-02-posting-search-matching
- Shipped: explicit `search_jobs` (JobSpy/Indeed) with `jobs/{policies,service,contracts}.py`, `infrastructure/llm/job_inference.py`, `infrastructure/jobspy_adapter.py`, benchmark `02-match`. 507 tests.
- Contract: identity = `apply_key` (tracking-stripped URL), fingerprint fallback; LinkedIn rows, board URLs and redirects dropped.
- Contract: requirements cached in DB; score, eligibility and route recomputed, not stored; no migration 0004 (frozen migration tests).
- Contract: route drop <50, close 50-59, advance >=60; unknown mandatory foreign eligibility parks at >=60; calls 0 (hit) / 1 / 2 (one repair).
- Deviation: src +394 plus runner +332 = 726 vs 600 target. `requisition_id` never set by the real adapter. `needs_profile_question` has no production consumer. Review items L2-L6 not confirmed fixed.
- Gap: p50 not measured; all checks synthetic; Stage 01 baseline not recorded.
- Open operator checks: `quick_test.py` item 2 (CA, authorized y, sponsorship n), then items 4/5 (second run must show cache=hit); verify tracking-param list on real ATS URLs.
- Unconfirmed review items: M1 redirect to LinkedIn not checked on the final host; held-out 02-match cases may be relabelled tuning copies (L4).

## stage-03-document-tailoring-review
- Shipped: `tailoring/` (service, documents, select_evidence), `infrastructure/llm/tailoring.py`, `tailor_benchmark`, CLI `document-review [--set on|off]`. 524 tests; stacked on Stage 02.
- Contract: one writer call per advance pair; model writes summary, bullets and letter only; code inserts employers, titles, dates, education and contacts; contacts never sent to the model.
- Contract: flags never trigger retry, route change or block; review pause on by default; max 3 revisions, only the flagged document goes to the model.
- Contract: handoff `HANDOFF {job_id, resume{revision, sha256}, letter{revision, sha256}}` (references only); private files, no migration.
- Deviation: src +595 (target 400), benchmark +226, tests +247. Writer prompt `tailoring-draft-v1` not tested on a live model.
- Open operator check (S03-04): `quick_test.py` menu 12 on an advance job; revise letter only, resume bytes unchanged; needs `MODEL_WRITER`.
- Known gap: `latest()` creates an empty private folder on read; tailor benchmark imports two private helpers from the 02 benchmark.

## stage-04-account-form-submission
- Shipped: `forms/` package, Playwright, IMAP and Keychain adapters, `apply` and `final-review` CLI, benchmark `04-forms`. 548 tests; stacked on Stage 03.
- Contract: known fields filled from confirmed facts and read back; legal, EEO, consent and ID fields never reach the model; sponsorship answered only for a named country with a confirmed record, else park.
- Contract: any required field in ERROR means skip (outranks park); CAPTCHA pauses with 0 model calls, no solver.
- Contract: passwords only in Keychain; final review on by default; submit attempt persisted before click, never replayed; "submitted" only after confirmation.
- Deviation: src about +1020 vs 900 target (real adapters); required consent checkboxes always park (no consent fact in schema). Smoke test synthetic only.
- Open operator check (S04-04): controlled test page (values, pause reasons, final review, submit confirmation). Auth, IMAP and button heuristics unverified on live sites.
- Known gap: real adapter reads a select without option `value` attributes as already chosen.

## stage-05-issue-resolution-recommendations
- Shipped: `resolve/` package, CLI `resolve --preferences-id`, recommendations (max 3 projects, 3 certificates), benchmark `05-resolve`. 560 tests; stacked on Stage 04.
- Contract: answers scoped per employer; a country or work-authorization fact saved once to the profile; never reused for another employer.
- Contract: resume keeps approved documents, no re-scoring; 1 recommendation model call per run (0 if pool empty), outputs filtered to known gaps; no migration.
- Deviation: +443 net without runner (target 400), +617 with it. Model answers on a form are not cached, so reopening costs 1 call per page. Leak metric checks only listed values.
- Open operator check (S05-04): finish a run with parked jobs, confirm outcomes and recommendations; browser path synthetic only. Merge order 02, 03, 04, 05.

## stage-06-prompt-and-benchmark-sweep
- Shipped: `python -m job_automation.bench all|<stage> [--live] [--save-dir D] [--compare A B]` (`bench.py`). Commit b181fb8 (J:).
- Contract: a prompt candidate is KEEP only if held-out accuracy is not lower and calls/item not higher. `--live` swaps in Ollama for 02, 03, 04 only.
- Stage 01 modules kept (2286 lines of tests import them). Net LOC +43 vs target <= 0 (known gap).
- Open: no candidate prompt compared live (S06-02 mechanism only). Owner runs `bench <stage> --live --save-dir` per prompt, then `--compare`. Deterministic sweep only partly evidenced. `quick_test.py` not retired.

## stage-07-live-end-to-end-run
- Shipped: `python -m job_automation run [--title --location --max-postings N --ats greenhouse,lever,ashby]`; `__main__.py` loads J:.env via `load_dotenv`; 07-run benchmark in `bench all`. Commit c2f1b14. Subcommands `apply` and a standalone `resolve` do not exist; `tailor` still exists (`job_search_cli.py`).
- Contract: `policies.route()` unchanged; park keeps original score; match-park has no record, route recomputed from facts (0 calls). `Job.apply_page` = `https://<apply key>` for apply-key fingerprints, else `aliases[0].url`. Resolver ERROR is `ERROR:<label>:<reason>`. CAPTCHA = human pause only; submit stays human.
- Deviations: no `env_file` in config.py (would load owner .env under pytest). Work-auth is y/n, Enter default only for Canada. Still-unknown parked posting reports `drop`/`parked`, not `NOT_ELIGIBLE`. DOM ERRORs carry no reason. `run` without title/location needs exactly one saved search.
- Open (NOT CHECKED, owner Mac + Ollama): `run --max-postings 10 --ats greenhouse,lever,ashby`. Pass = a real posting reaches filled form and stops at final review; check report reasons, calls/posting, CAPTCHA pause/resume.
- Open (unverified on real postings): requisition_id regex; employer apply URL; CAPTCHA detection. README line 22 names removed `tailor`.
- 07-run candidate is seeded by SQL, not real intake. Deferred: form-answer cache, private files to SQLite, live prompt comparisons.

## stage-08-job-extraction-line-evidence
- Shipped: `jobs-extract-requirements-v3`. Lines numbered (`1: text`) in `<untrusted_job_description>`; DTOs carry `line: int`; `_evidence(line, lines)` in `infrastructure/llm/job_inference.py` builds the quote. Commit 7bbb199 (off main 9b7aaa8).
- Contract: out-of-range line raises `jobs:unsupported_evidence` (one repair). Terms inherit group line. Evidence = whole line, <= 500 chars. Domain model and SQLite unchanged.
- Fix FB1: long paragraph lines past char 500 failed grounding. Fix wraps with `textwrap.wrap(line, 500)` (verify-fix-long-lines.patch). Receipt still shows `[:500]`; confirm it landed.
- Deviations: 07-run fixtures and `test_job_search_cli.py` edited (owner OK). Known gap: a requirement split across two lines cannot be expressed. `JOB_VALIDATOR_ID` still says `exact-quote`.
- Open (NOT CHECKED): `bench 02-match --live` on Ollama qwen3.5:9b, num_predict=1500; expect no schema_validation truncation.

## stage-09-engineering-audit-hardening
- Shipped: 18 audit fixes, commit 622ed98 (branch off stage-08 7bbb199). Key: `Delivery.status == handed_off` gates form opening; `enter_code` inspects page; account saved only after ok/verify; country codes by full name or US/UK aliases only; `--max-postings` counts `_cache`; `submitted` catches only PlaywrightTimeoutError; ImapMail HTML and multi-part TLD fixes.
- Contract: no schema, prompt or public signature change; 0 new LLM calls. Bare 2-letter country codes no longer match. Radio reported as `checkbox`. Multi-part TLD uses a small heuristic list, not PSL.
- Deviations: owned httpx client closed per fetch, not at container teardown. Tests +362 vs +200 target.
- Open (NOT VERIFIED on real ATS): `enter_code` and `submitted` behaviour. Chromium test skips unless `playwright install chromium`.
- Open (operator): the `quick-test-stage01-v3.patch` for `quick_test.py --check-stage-01` was never applied and is no longer on disk; redo if that check is still wanted.
- Fail-safe: a success page containing "invalid", "incorrect", "expired" or "wrong code" reads as rejected.

## fix-bench-macos-tmp-symlink
- Shipped: `Path(folder).resolve()` at 5 benchmark temp-folder call sites; sqlite guard unchanged. Fixed by 571a922 via stage-09 merge (PR #12).
- Open: Mac check `TMPDIR=<symlink> pytest -q` (expect 577) and `bench all`. No result recorded.

## fix-ci-mypy-playwright
- Shipped: `.github/workflows/ci.yml` sync adds `--extra browser`; README line 37 matches. No mypy or lock change.
- Resolved: main CI green since 23ea1ee.
- Info: `ruff format --check` fails on pre-existing files (not a gate); `pytest -m browser` never run in CI.

## stage-10-job-requirements-extraction
- Shipped: requirements extracted from labelled JD blocks with a rule draft; catalog drafting in the match bench (a808614, PR #18).
- Open: owner live run.

## stage-11-pipeline-redesign (+ fix-11, fix-12)
- Shipped: bounded one-posting-at-a-time pipeline (JobSpy request cap, chunked JD, run up to tailoring), migration `0004` `pipeline_postings` (insert-only), extraction prompt field rules, few-shot and cues; candidate preflight, explainable skips (f3322f7, a8df93a).
- Consequence found later: recorded skips are permanent (run-1 audit F40).

## stage-12-intake-field-prompts
- Shipped: intake facts entered field by field with one confirm; work authorizations; `profile` / `gaps` short commands (afb50c0). No model path.

## stage-13-single-call-extraction
- Shipped: one batched extraction call per JD with per-chunk keyword hints (f3f0839).

## stage-14 / stage-15
- Shipped: `quick_test.py` as a thin menu over the real workflow (eba9626); owner checks moved to a separate file, legacy checks removed (3b51aa7).

## stage-16-extraction-quality
- Shipped: every listed skill kept, `any_of` groups, full-line evidence (562c684, PR #25).

## stage-16b + stage-17-review-findings-fixes
- Shipped: review fixes, structured PDFs, interactive terminal app (`app.py`), JSONL LLM tracing, `pandas` benchmark charts (016f0ec).

## stage-18-slim-job-extraction
- Shipped: `job-model-extract-v6` (model fills skills, years and facts only; requirement lines filled by code), deterministic prescreen, JD-hash cache (migration `0005`) (80d4499).
- Regression found later: requirement lines that name no skill are lost (run-1 audit F1).

## stage-19-tailoring-evidence
- Shipped: per-posting evidence ranking, compact writer brief instead of the raw JD, résumé order and format (728a5bf, b7d973b).
- Regression found later: the writer no longer sees duties; facts cut by list order (run-1 audit F13, F14).

## stage-20-tailoring-writer
- Shipped: `tailoring-draft-v3`, fact-linked bullets, facts-only checker, deterministic letter-sentence drop (8b7165f).
- Found later: near-verbatim bullets only; misattribution and gap admission not detected (run-1 audit F19–F21).

## stage-21-batch-rank-and-pipeline-cleanup
- Shipped: whole-page scoring then coverage-ordered tailoring, one-page PDF auto-fit, single indeed lookup pass without title expansion (ccec167).

## stage-22-patchright
- Shipped: Patchright replaces Playwright for all browser adapters (installed Chrome channel, persistent profile); form-stage browser fixes (2430383, cf6f2db). Decision recorded in the decision register.
- Open: the 2026-12-12 live runs (18:40–19:28 UTC) predate this commit (20:48 UTC), so their `FormError`s (context destroyed, `Locator.fill` timeout) and the false `MISSING:Email address` park (run-1 audit F42, F43) must be re-checked on Patchright.
- Merged later; the re-check is an owner operator check.

## stage-24 to stage-30 (run-1 audit fixes)
- Shipped: 24 docs and benchmark history in the repository; 25 résumé renderer (grouped skills, certifications, languages, locations); 26 skill catalog aliases and implied skills; 27 `job-model-extract-v7` (verbatim requirement lines, duties, `any_of`); 28 group-based matching with years and degree statuses and W3 ranking; 29 `tailoring-draft-v4` writer brief (posting asks, relevance-ranked facts, full-profile grounding); 30 document gate before the form (hard flags park, one revision).
- Open: owner operator checks for 25–30 (see known issues).

## stage-31-langgraph-run (PRs #41)
- Shipped: the whole `run` as one LangGraph graph with interrupts (CAPTCHA, document review, final review, resolve) and `SqliteSaver` resume (`run --resume [RUN_ID]`, `run-state.db`); outcomes `applied` / `parked` / `failed` in migration `0006` (`posting_outcomes`, `submit_attempts` ledger so a replay never clicks twice); sha256 check of recorded documents; resolve step inside `run` (`x<n>` closes a posting); up to `run_max_postings` (default 3) ranked postings per run; report, trace and email-label fixes. Closes F40–F44, F46–F48.
- Open: owner operator check (live Ollama, browser, Ctrl-C then `--resume`).

## stage-31b-max-postings-clamp (PR #42)
- Fixed: `run` no longer fails when `RUN_MAX_POSTINGS` is above 5; it is capped at 5 (D19).

