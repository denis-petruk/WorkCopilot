# Research: architecture-migration

Status: factual / read-only | checkout SHA: **unavailable — no `.git` in the checkout** | date: 2026-11-29
Scope: current `job_automation` checkout, safe source/config/test/frontend paths only. No production, test, manifest or CI edits. Only this research file and the earlier setup artifacts were written.

## 1. Scope and baseline

### 1.1 Checkout evidence

| Item | Fact |
|---|---|
| Root | `job_automation/` (Git metadata absent; `git status`, `git branch`, `git rev-parse` all fail) |
| Size | 217 files excluding `.venv`/`node_modules`; 15,915 source lines; 10,968 backend test lines; 2,837 frontend source lines |
| Test modules | 23 backend `test_*.py`; 17 frontend test files |
| Baseline environment | Python 3.12.14 `.venv`; Node 26.13.1 / npm 11.20.0; uv 0.12.13 |
| Dependency state | `uv pip install -e '.[dev,browser,test]'` with a local `mcp>=2.3,<3` override; `fastmcp 4.2.6`, `mcp 2.3.0`, `langchain 1.5.2`, `pandas 3.1.1` |
| Runtime data | `data/`, `resumes/`, `credentials/`, `output/`, `runs/`, `.browser_profile/`, `.cache/` absent. A `.env` exists and was **not read**; it remains unaudited. |
| Archive | Not present in the supplied checkout; no runtime data restored |

The manifest is internally unsatisfiable as written: `pyproject.toml:41` requires `fastmcp>=4.2.0,<5.0`, whose 4.2.x releases require `mcp>=2.3.0,<3.0.0`, while `pyproject.toml:53` pins `mcp>=1.0.0,<2.0`. This is a setup baseline fact, not a source defect observed at runtime.

### 1.2 Commands actually run (this checkout, after dependency recreation)

| Command | Exit | Observed result |
|---|---|---|
| `.venv/bin/python -m compileall -q src tests` | 0 | pass |
| `.venv/bin/python -m ruff check src tests` | 0 | `All checks passed!` |
| `.venv/bin/python -m pytest -q --tb=short` | 1 | **379 passed, 9 failed, 4 deselected in 20.00 s** |
| `cd frontend && npm run typecheck` | 0 | pass |
| `cd frontend && npm run lint` | 0 | pass |
| `cd frontend && npm test` | 0 | 112 passed, 0 failed |
| `cd frontend && npm run build` | 0 | `app.js 261.2kb`, `app.css 14.7kb` |

Baseline failures, reproduced but not fixed:

1. `tests/test_architecture_boundaries.py::test_inward_only_imports_and_web_package_confinement` — wall-clock assertion at `tests/test_architecture_boundaries.py:46` measured 0.1707 s against `< 0.15`. The same test passed in isolation (0.31 s total test time).
2. Eight `NameError: cannot access free variable` failures in `tests/test_pipeline_misc.py` at `:707`, `:1697`, `:2156`, `:2238`, `:3212`, `:3269` (and related cases): function-local classes are referenced in their own method annotations. Python 3.12 evaluates annotations eagerly; the identical pattern succeeds on the host Python 3.15. Affected tests: `test_playwright_driver_radiogroup_missing_auth_and_submit_guards`, `test_phase3_playwright_driver_listbox_hydration_and_escape_cleanup`, `test_phase3_ollama_client_health_timeout_and_one_shot_schema_repair`, `test_phase3_playwright_frames_shadow_alerts_repeaters_chips_and_jsonld`, both `test_verification_tab_stops_on_blocker_without_waiting_or_closing` parameters, and both `test_wizard_click_stops_before_wait_on_blocker` parameters.

No live Ollama request, ATS navigation, email read, Keychain access or personal-data read was performed in this research.

## 2. Current components

### 2.1 Entry point, composition root and configuration

| Path:line | Symbol/contract | Observed behavior | Tests/evidence |
|---|---|---|---|
| `pyproject.toml:11` | `requires-python = ">=3.11"` | Declared compatibility; CI matrix is 3.11/3.12 | `.github/workflows/ci.yml:13` |
| `pyproject.toml:74` | `job-agent = "presentation.web_api:web_main"` | Single zero-argument console entry | `tests/test_web_entry.py:test_single_zero_argument_entry_point` (via boundary test) |
| `src/presentation/web_api.py:437-460` | `web_main()` | Rejects any argv; validates `JOB_AGENT_WEB_PORT` in 1..65535; binds `127.0.0.1`; prints TEST LANE banner when enabled | `tests/test_web_entry.py` (7 tests) |
| `src/presentation/composition.py:31-35` | `DATA_DIR`, `CACHE_DIR`, `CREDENTIALS_DIR`, `BROWSER_PROFILE_DIR`, `DIST_DIR` | All paths are **inside the repository** (`data/`, `.cache/`, `credentials/`, `.browser_profile/`, `frontend/dist`) | inspection |
| `src/presentation/composition.py:84-180` | `build_web_app()` | Constructs JSON stores, `JsonFileCache`, `OllamaLLMClient`, `ReportLabPdfRenderer`, `LocalEmailMcpProvisioner`, `JobSpyScraper`, `FileResumeParser`, credential store, browser factory, graph factory, `RunManager`, FastAPI app | `tests/test_web_composition_e2e.py` |
| `src/presentation/web_api.py:46-59` | `_guard_mutation()` | Requires `Origin` equal to `http://Host` and `Sec-Fetch-Site: same-origin` for mutations; no token/session identity | `tests/test_web_api.py`, frontend `client.test.ts` |
| `src/presentation/web_api.py:114-125` | `_parse_web_port()` | Strict integer range 1..65535 | `tests/test_web_entry.py` |

Configuration is read directly from environment variables in multiple modules (`src/infrastructure/ollama_client.py:66-99`, `src/presentation/composition.py:31-35`, `src/presentation/web_api.py:443-450`). No `pydantic_settings.BaseSettings` or central settings object exists in `src/`.

### 2.2 Domain

| Path:line | Symbol/contract | Observed behavior |
|---|---|---|
| `src/domain/candidate.py:556-626` | `Candidate` | Aggregate of first/last name, location, phone, email, social links, `experience`, `projects`, `education`, `skills`, `certifications`, `languages`, `interests`, `work_authorizations`, `demographics`, `desired_compensation`, `work_mode_preference`, `referrals`, `current_obligations`, `background_check_willingness`, `learned_answers`. No `schema_version` or `revision` field exists. |
| `src/domain/candidate.py:319-363` | `Skill` | `name`, `status` (`Confirmed`/`Missing`), `normalized_name()`, heuristic `matches()`/`is_related()` using variants, equivalence and initialisms |
| `src/domain/candidate.py:365-411` | `Outcome` | Quantified numeric outcome with change type, unit, skill, process |
| `src/domain/candidate.py:413-456` | `Experience` | Employer/title/dates/location/skills/outcomes/takeaways; `relevance_score()` |
| `src/domain/candidate.py:458-494` | `Project` | Name/stack/link/outcomes/takeaways |
| `src/domain/candidate.py:496-531` | `Education`, `Certification` | Typed education and credential records |
| `src/domain/candidate.py:628-780` | `apply_single_answer()`, work-auth/EEO/profile updates | Validates hard-PII rejection, work-authorization country and sponsorship polarity, location/link updates, learned answers |
| `src/domain/candidate.py:1030-1173` | `from_parsed_resume()` | Deterministic résumé parsing into Candidate; no merge of a revised master |
| `src/domain/candidate.py:1781-1793` | `StoredCandidateProfile` | Profile envelope with `profile_id`, `resume_path`, `resume_sha256`, `parser_version`, `candidate`, `updated_at`; `parser_version` is the only stored version field |
| `src/domain/job.py:168-279` | `Job` | Typed posting: title/company/seniority/employment/remote/location/compensation/required and preferred skills/minimum years/education/certifications/alternative qualifications/languages/responsibilities/URL. `from_posting()` normalizes raw scraped dicts. |
| `src/domain/search.py:95-190` | `SearchQuery` | Structured role, domain keywords, location, country, seniority, remote; deterministic `matches_posting()` and `matches_seniority()`; generic title-word filtering |
| `src/domain/search.py:192-213` | `RankedJob`, `SkippedJob` | Ranked job with canonical URL/fit score; skip record reasons `duplicate`, `obvious_miss`, `review_declined`, `pipeline_error`, `blocked` |
| `src/domain/matching.py:10-26` | `MatchReport` | 1-100 score, decision `apply`/`review`/`no-apply`, matched/missing skills, reasons |
| `src/domain/application.py:32-58` | `FormField` | selector, label, field type, options, required, placeholder, current value, repeater section, frame selector, multi-select |
| `src/domain/application.py:56-71` | `FieldAnswer`, `FormFillPlan` | Planned value/needs-human/eligibility flags; batched answers with eligibility summary |
| `src/domain/application.py:219-323` | `ProfileFieldPrompt`, `ApplicationRecord`, `FormFillOutcome`, `RetryPolicy`, `SiteCredential`, email models | Profile prompt and application lifecycle contracts; retry ladder max 3 attempts with backoff `(0, 400, 900)` ms |
| `src/domain/application.py:325-379` | `is_hard_pii_question()`, hard-PII regex | SSN/SIN, DOB, passport/government ID, criminal record, background/credit check, clearance, drug test |
| `src/domain/application.py:482-694` | `resolve_deterministic_field()` | Deterministic policy for background willingness, hard PII, work auth/sponsorship, EEO decline, compensation, referrals/obligations, learned answers |
| `src/domain/tailoring.py:51-62` | `METRIC_SPEC`, `METRIC_KEYS` | Eight weighted metrics: truthfulness 25 hard floor 1.00; evidence coverage 15 soft 0.90; metric density 15 soft 0.40; JD term coverage 15 soft 0.60; term discipline 10 soft 0.85; ATS text ratio 10 hard 0.98; cliché-free 5 hard 1.00; section completeness 5 hard 1.00 |
| `src/domain/tailoring.py:282-502` | `TailoredResume` | Headline/summary/skills/experience bullets/project bullets; factual, style, voice and keyword validators; render dictionary |
| `src/domain/tailoring.py:503-556` | `CoverLetter` | Dedicated 5-slot letter schema with factual validation |
| `src/domain/tailoring.py:557-588` | `TailoringDelta` | Summary, experience/project bullets, supported skills |
| `src/domain/tailoring.py:589-623` | `TailoringAuditReport` | All rules pass and exactly one page, enforced by model validation |
| `src/domain/tailoring.py:625-754` | `ResumeQualityReport.evaluate()` | Deterministic 0-token metrics from candidate/job/delta/letter/PDF text; weighted score; hard-floor flag |
| `src/domain/tailoring.py:765-771` | `ApplicationPackage` | Resume PDF, optional cover-letter PDF, audit, quality |

No domain class for a canonical skill catalog, `SkillRelation`, `SkillExperience`, qualification resolver or central `BlockerPolicy` exists in `src/`.

### 2.3 Application use cases

| Path:line | Symbol/contract | Observed behavior | Tests |
|---|---|---|---|
| `src/application/ports.py:56-75` | `LLMClient` Protocol | `model_name`, `async invoke(prompt, schema, model_env, num_predict)`, health, usage | `tests/test_ports_usage.py` |
| `src/application/ports.py:121-163` | `BrowserFormDriver` Protocol | open/read posting/enter form/detect blocker/auth/extract/advance/fill/upload/capture login/close; includes auth and verification methods but no submit method | `tests/test_playwright_contract.py` |
| `src/application/ports.py:165-175` | `CredentialStore` | get/save/delete/needs_credentials | `tests/test_ports_usage.py` |
| `src/application/ports.py:205-234` | `ApplicationStore`, `CandidateStore`, `SkippedJobStore`, `ApplicationPackageRenderer` | JSON-backed stores and renderer contracts | `tests/test_ports_usage.py` |
| `src/application/orchestrator.py:149-188` | `ProperSearchState` | Single large Pydantic graph state: resume/query/search/queue/candidate/current job/package/prompts/skips/counts/test lane | `tests/test_orchestrator_flow.py` |
| `src/application/orchestrator.py:195-625` | `build_proper_search_workflow()` | One 8-node `StateGraph`: `prepare_search` → `setup_email_mcp` → `select_next` → `prepare_package` → `fill_current_form` → `ask_single_question` → `human_review_gate` → `persist_outcome`; conditional commands; `MemorySaver` | `tests/test_orchestrator_flow.py` |
| `src/application/orchestrator.py:103-145` | `build_default_serde()` | 38-entry msgpack allowlist, deque-free; guarded by `tests/test_architecture_boundaries.py:73` |
| `src/application/orchestrator.py:282,321,486,519` | `interrupt()` calls | Stages `configure_email_mcp`, `approve_review_job`, `collect_single_field`, `review_submission` | `tests/test_orchestrator_flow.py:133` |
| `src/application/discovery.py:89-140` | `deduplicate_jobs()` | Canonical URL dedupe, cross-board `(company,title,city)` dedupe, site priority Indeed > LinkedIn > other, distinct vacancy preservation | `tests/test_discovery_slice.py`, `tests/test_pipeline_misc.py:29,60` |
| `src/application/discovery.py:142-179` | `fetch_jobs()` | One scraper call with `results_wanted*2`; discipline/seniority filter; dedupe; sort | `tests/test_discovery_slice.py` |
| `src/application/discovery.py:181-202` | `discover_jobs()` | LLM query parse + `asyncio.to_thread(fetch_jobs)`; **one search pass, no expansion pass** | inspection |
| `src/application/discovery.py:204-323` | `cleanse_and_rank_jobs()` | Whole-batch dedupe, prior APPLIED/SKIPPED exclusion, `Job.from_posting()`, `match_candidate_to_job()`, skip persistence, rank by fit score | `tests/test_discovery_slice.py:205` |
| `src/application/matching.py:87-188` | `_evaluate_eligibility()` | Work authorization and remote-country restriction, no-sponsorship clause, country/province/city location, seniority gap ≥2, education and years as **review flags**, certifications/languages |
| `src/application/matching.py:191-235` | `match_candidate_to_job()` | Required skills weight 80, preferred 20; no-apply if hard blocker or score `<20`; review if score `<75` or any review flag; otherwise apply. No 50% required-coverage rule, no 2-year shortfall rule, no 60 threshold, no scoring-policy version |
| `src/application/tailoring.py:45-272` | `build_tailoring_context()` | Deterministic evidence ranking and prompt context; matched skills first; max 4 roles (2 for cover letter) |
| `src/application/tailoring.py:515-592` | `tailor_application_package()` | One `TailoringDelta` generation, optional repair on blocking errors or ≥2 style warnings, separate cover-letter draft, render, quality floor; one additional quality repair if no prior repair; then `QualityFloorError` |
| `src/application/tailoring.py:490-512` | `_draft_cover_letter()` | Cover-letter failure is dumped and degrades to resume-only; does not drop the job |
| `src/application/form_filler.py:422-664` | `match_standard_field()` | Deterministic contact/date/phone/location/file/repeater/skill fields; EEO/background consent requires human; uploads resume and cover letter |
| `src/application/form_filler.py:729-864` | `_handle_auth_gate()` | Sign-in/create-account, credential storage, verification reader, bounded 4-hop auth handling |
| `src/application/form_filler.py:866-1219` | `fill_application_outcome()` | Multi-step wizard loop, deterministic + batched LLM filling, blocker/auth abort, repeater growth, no submit click |
| `src/application/form_filler.py:1241-1325` | `fill_application_with_retries()` | Max 3 attempts, backoff, progress callback, retry exhaustion |
| `src/application/extraction.py:46-100` | `parse_job_record()` | Normalized job text, SHA-256, URL; max `MAX_JOB_CHARS` |
| `src/application/extraction.py:104-161` | `extract_candidate()`, `extract_job()` | Cache key includes content/schema/prompt/model; interest inference cached; Job structured output |

### 2.4 Infrastructure adapters

| Path:line | Symbol/contract | Observed behavior |
|---|---|---|
| `src/infrastructure/ollama_client.py:56-190` | `OllamaLLMClient` | Local `ChatOllama`, strict JSON Schema, `num_ctx <= 8192`, model env routing, one `asyncio.Lock` around invocation, one schema-repair retry, token usage counters |
| `src/infrastructure/credential_vault.py:29-204` | `KeyringEncryptedCredentialStore` | Fernet vault at `credentials/vault.enc`; master key from OS keyring; PBKDF2 passphrase fallback; atomic `0600` writes |
| `src/infrastructure/browser_factory.py:19-30` | `build_browser()` | Test lane requires `FakeAtsBrowser`; otherwise always-headed Playwright wrapped by `McpBrowserFormDriver` |
| `src/infrastructure/playwright_driver.py` (1009 lines) | `PlaywrightFormDriver` | Browser/page lifecycle, form extraction, auth, uploads, blocker detection; cited by port contract tests |
| `src/infrastructure/mcp_browser_server.py:22-90` | `ALLOWED_TOOLS`, `create_browser_mcp_server()` | Exactly five tools: `open_job`, `extract_fields`, `fill_field`, `upload_file`, `close_browser`; no submit/JS tool |
| `src/infrastructure/gmail_mcp_client.py:165,210-215` | Gmail reader allowlist | `ALLOWED_TOOLS = {search_emails, read_email}`; rejects other tools |
| `src/infrastructure/icloud_mcp_client.py:175-186` | iCloud reader | Forces `ICLOUD_ENABLE_WRITES=0` in the MCP subprocess environment |
| `src/infrastructure/jobspy_scraper.py:49-88` | `JobSpyScraper` | Per-site isolated `python-jobspy` calls; normalized column subset; site failures logged and skipped |
| `src/infrastructure/resume_parser.py` | `FileResumeParser` | PDF/DOCX text and hyperlink extraction; no absolute paths exposed through the library port |
| `src/infrastructure/email_mcp_router.py` | `LocalEmailMcpProvisioner` | Gmail/iCloud readiness inspection and reader construction; OAuth key staging; no secret in DTOs |

### 2.5 Persistence

| Path:line | Symbol/contract | Observed behavior |
|---|---|---|
| `src/persistence/candidate_store.py:36-82` | `JsonCandidateStore` | `data/candidates.json`; profiles keyed by résumé SHA-256 prefix; `load_active` requires exact hash and `PARSER_VERSION`; atomic `0600` writes |
| `src/persistence/application_store.py:13-74` | `JsonApplicationStore` | `data/applications.json`; canonical URL key; `applied_urls()` only for `status == "applied"`; fingerprints for applied records; atomic `0600` writes |
| `src/persistence/skipped_job_store.py:13-51` | `JsonSkippedJobStore` | `data/skipped_jobs.json`; canonical URL key; upsert; atomic `0600` writes |
| `src/persistence/json_cache.py:29-67` | `JsonFileCache` | `.cache/<namespace>/<sha>.json`; path-segment validation and root containment; atomic `0600` writes |
| `src/persistence/resume_library.py` | `FileResumeLibrary` | Read-only résumé summaries with 16-hex opaque IDs; no absolute paths in summaries |

No `sqlite3`, SQL schema, migration runner, WAL/foreign-key configuration or repository classes exist in `src/`.

### 2.6 Presentation, HTTP/SSE and run lifecycle

| Path:line | Symbol/contract | Observed behavior | Tests |
|---|---|---|---|
| `src/presentation/run_manager.py:132-270` | `RunManager` | One active run per process; `start`, `answer`, `cancel`, `shutdown`; 22-char run IDs; marker files in temp dir detect lost runs | `tests/test_run_manager.py` (34 tests) |
| `src/presentation/run_manager.py:203-229` | `snapshot()` | Coarse `RunSnapshot`: status/stage/queue/current/pending/quality/usage/lost events/summaries; no paths/secrets | `tests/test_web_contracts.py` |
| `src/presentation/run_manager.py:231-244` | `answer()` | Stale interrupt token and stage rejected; resume task created after clearing pending | `tests/test_web_api.py` |
| `src/presentation/run_manager.py:38-43` | Event budgets | `MAX_EVENTS=2000`, `MAX_EVENT_BYTES=2 MiB`, `MAX_CRITICAL_BYTES=64 MiB`, `MAX_ARTIFACTS=50`; critical kinds `interrupt`, `error`, `done`, `quality` |
| `src/presentation/run_manager.py:551-598` | `_emit()` / `_emit_critical()` | Noncritical frames trimmed; critical frames pinned until acknowledged; oversized single critical frame admitted when backlog empty | `tests/test_run_manager.py` |
| `src/presentation/run_manager.py:616-625` | `acknowledge()` | Rejects seq <0 or > produced; idempotent; drops acknowledged frames | `tests/test_run_manager.py` |
| `src/presentation/run_manager.py:640-662` | `events()` | Replay from cursor; snapshot frame on gap; terminal snapshot; lost-run snapshot | `tests/test_run_manager.py` |
| `src/presentation/web_api.py:127-436` | `create_app()` | Routes: preflight, resumes, maintenance clean/reset, iCloud password, Gmail OAuth keys/auth, runs create/get, interrupt answer, cancel, event ack, SSE events, artifact, static index/assets | `tests/test_web_api.py` (19 tests) |
| `src/presentation/web_api.py:341-388` | SSE endpoint | `Last-Event-ID` cursor, keepalive comments, no-cache, terminal tail, disconnect does not cancel | `tests/test_web_api.py`, frontend `App.test.tsx` |
| `src/presentation/web_api.py:390-406` | Artifact route | PDF only, no-store, nosniff, inline filename; `RunManager.artifact()` enforces output-root containment and rejects symlinks | `tests/test_upload_security.py`, `tests/test_run_manager.py` |
| `src/presentation/web_contracts.py:240-274` | `InterruptView`, `RunSnapshot` | Stage-specific views; bounded text/lists; no raw prompts/secrets | `tests/test_web_contracts.py` (14 tests) |
| `src/presentation/redaction.py:30-82` | `redact_secrets()`, `configure_logging()` | Regex secret redaction and logging filter; runtime secrets registered with the root filter | `tests/test_redaction.py` |
| `src/presentation/pdf_renderer.py:350-516` | `ReportLabPdfRenderer` | One-page PDF, deterministic trimming, text extraction verification, cover-letter rendering | `tests/test_pdf_roundtrip.py` |

There is no `EventBus` module and no in-process publish/subscribe abstraction. `RunManager` emits directly into a per-run list; FastAPI streams that list.

### 2.7 Frontend

| Path:line | Symbol/contract | Observed behavior | Tests |
|---|---|---|---|
| `frontend/src/contracts.ts:1-28` | `METRIC_KEYS`, `STAGES`, `EVENT_KINDS` | 8 metric keys; 4 stages; 6 SSE kinds (`progress`, `quality`, `interrupt`, `error`, `done`, `snapshot`) | `contracts.test.ts`, `drift.test.ts` |
| `frontend/src/contracts.ts:185-222` | `RunSnapshot`, `RunAnswer` | Mirrors Pydantic snapshot; answers include skip/retry/value/provider/approved/applied/skipped/blocked | `contracts.test.ts` |
| `frontend/src/api/sse.ts:40-150` | `connectSse()` | One EventSource; dedupe by `lastSeq`; ack queue flushes sequentially; snapshot recovery; close-after-flush | `sse.test.ts`, `App.test.tsx` |
| `frontend/src/api/client.ts:77-151` | Typed client | Same-origin credentials; all REST/artifact paths; 204 tolerance | `client.test.ts` |
| `frontend/src/screens/Review.tsx:131-175` | Review actions | "Mark submitted" sends `{outcome:"applied", acknowledged_manual_submit:true}`; retry; skip with optional reason. **No submit control exists.** | `Review.test.tsx:50` |
| `frontend/src/App.tsx` (377 lines) | Screen orchestration | Preflight/setup/searching/queue/workspace/review/done/retrying/failed; heading focus management; stream lifecycle | `App.test.tsx` |
| `frontend/DESIGN.md`, `frontend/src/styles/tokens.css` | Design system | Dark burgundy, pixel-inspired, square geometry, no animation; drift tests enforce palette/tokens/a11y | `drift.test.ts` |
| `frontend/package.json` | Dependencies/scripts | React 19, TypeScript, esbuild, ESLint, jsdom; no Electron; scripts dev/build/typecheck/lint/test | `drift.test.ts:45` |

### 2.8 Tests and CI

| Area | Evidence |
|---|---|
| Architecture/capability guards | `tests/test_architecture_boundaries.py` — inward imports, web packages confined to presentation, no submit capability, 38-entry serde allowlist, test-lane env read only in orchestrator/web_api, terminal CLI retired, single entry point |
| Domain/unit | `test_domain_matching.py` (14), `test_domain_profile_policy.py` (15), `test_domain_quality.py` (13), `test_domain_tailoring.py` (16), `test_resume_library_slice.py` (8) |
| Workflow/API | `test_orchestrator_flow.py` (11), `test_run_manager.py` (34), `test_web_api.py` (19), `test_web_contracts.py` (14), `test_web_entry.py` (7), `test_web_composition_e2e.py` (1) |
| Adapters/security | `test_form_fill_slice.py` (15), `test_upload_security.py` (3), `test_redaction.py` (4), `test_playwright_contract.py` (7), `test_pdf_roundtrip.py` (5) |
| Frontend | 17 files, 112 tests: App, Review, Approve, EmailSetup, SearchQueue, Setup, Workspace, RunRail, UI, client, SSE, contracts, drift, safeHref, statusTone, screenKey |
| CI | `.github/workflows/ci.yml:13,22-26` — Python 3.11/3.12, `pip install -e ".[test]"`, `ruff check src tests`, `pytest -q`; no compileall, frontend job, reviewer gates or browser lane |

## 3. Current data and workflow flow

1. **Startup:** `job-agent` calls `web_main()` (`src/presentation/web_api.py:437`), which validates no argv and the port, configures logging, builds the app via `presentation.composition.build_web_app()` (`:84`), and runs uvicorn on `127.0.0.1`.
2. **Run start:** `POST /api/runs` → `RunManager.start()` (`src/presentation/run_manager.py:168`) resolves a résumé by opaque ID, creates the single graph, emits `started`, and drives the graph in an asyncio task.
3. **Search/rank:** `prepare_search` node (`src/application/orchestrator.py:219`) extracts or loads the Candidate, parses the query through the LLM, does one scraper call, then `cleanse_and_rank_jobs()` (`src/application/discovery.py:204`). Prior APPLIED/SKIPPED URLs are excluded; hard mismatches are persisted as `obvious_miss`.
4. **Review-job gate:** `select_next` (`:300`) re-runs matching. `review` decisions pause at `approve_review_job` unless the test lane is active; decline creates a `review_declined` skip.
5. **Tailoring:** `prepare_package` (`:368`) calls `tailor_application_package()` (`src/application/tailoring.py:515`): one delta generation, one possible content repair, separate cover-letter draft, render, quality floors, one possible quality repair.
6. **Form filling:** with `auto_fill`, `fill_current_form` (`:427`) calls `fill_application_with_retries()` (`src/application/form_filler.py:1241`); deterministic fields first, then one batched LLM plan for remaining custom fields; auth, CAPTCHA/blocker, hard PII and missing profile facts pause for the human; no submit click.
7. **Human review:** `human_review_gate` (`:513`) pauses at `review_submission` with job, unanswered fields, warnings, blocked/retry flags, audit and quality. The browser can return `retry` (refill) or a terminal outcome; the UI uses "Mark submitted" with `acknowledged_manual_submit`.
8. **Persistence of outcome:** `persist_outcome` (`:537`) saves `ApplicationRecord` as `applied` or a `SkippedJob` reason, pops the queue, increments the processed count only for applied, and ends at quota/empty queue.
9. **SSE:** `GET /api/runs/{id}/events` replays after `Last-Event-ID`, emits keepalives, snapshots on gaps, and retains critical frames until ack. The frontend queues acknowledgements sequentially and recovers by snapshot on reconnect.
10. **Terminal state:** `RunSnapshot` carries counts, queue, current job, pending interrupt, quality, usage, lost-event count and summaries; no final report or career analyzer exists.

### 3.1 Matching, tailoring and form-policy numbers observed

- Matching composition: required skills 80 points, preferred 20; `score = round(earned/possible*100)`; no required skills → 50 (`src/application/matching.py:202-209`).
- Decisions: hard blocker or `<20` → `no-apply`; `<75` or any review flag → `review`; otherwise `apply` (`:222-227`).
- Experience shortfall: any estimated years below the stated minimum becomes a **review flag**, not a skip (`:167`). Education below requirement and unknown education are review flags (`:155-165`). Seniority gap ≥2 is a hard blocker (`:150`).
- No required-skill coverage percentage gate, no 2-year shortfall tolerance and no 60 score threshold exist in `src/application/matching.py`.
- Tailoring quality floors: truthfulness, ATS text ratio, cliché-free and section completeness are hard; the other four are soft (`src/domain/tailoring.py:51-60`). Score weights total 100.
- Cover letter is optional in the package type (`src/domain/tailoring.py:765-771`) and failures degrade to resume-only (`src/application/tailoring.py:490-512`).
- Form policy: hard-PII regex and `needs_human=True`; background willingness from profile; EEO decline option; work authorization/sponsorship scoped by country; referral/obligation defaults; compensation bracket matching; learned answer precedence (`src/domain/application.py:482-694`).
- Submit surface: no function named `submit_application`/`submit_job_application`/`submit_final_form` exists in `src/` (grep returned no matches). The browser MCP has no submit/JS tool (`src/infrastructure/mcp_browser_server.py:22`). The UI has no submit control (`frontend/tests/Review.test.tsx:50`).
- Test lane: only `orchestrator.py` and `web_api.py` read `JOB_AGENT_TEST_LANE`; `build_proper_search_workflow` rejects any browser that is not exactly `FakeAtsBrowser` (`src/application/orchestrator.py:203-207`); `test_lane` skips only email setup and review-job approval (`:270-274`, `:308-310`).

### 3.2 Persistence and artifacts

- Candidate profiles, applications and skips are separate JSON files under `data/` with `0600` atomic writes and parent directory `0700` (`src/persistence/*.py`).
- Application artifacts are generated under `output/<run_id>/<company>_<title>/` and registered with opaque artifact IDs; `RunManager.artifact()` checks output-root containment and rejects symlinks (`src/presentation/run_manager.py:664-674`).
- Generated PDFs are verified by text extraction and one-page audit before review (`src/presentation/pdf_renderer.py:311-327`, `src/domain/tailoring.py:589-623`).
- Skip handling records the skip and advances the queue; no code deletes the generated résumé for that job (grep for `unlink` found only renderer temp cleanup and legacy cache cleanup).

## 4. Seed-claim verification

| Seed/source-note claim | Observed |
|---|---|
| `Candidate`, `Skill`, `Experience`, `Project` exist at cited lines | Confirmed at `candidate.py:556,319,413,458` |
| `LLMClient`, `BrowserFormDriver`, `CredentialStore`, `ApplicationStore`, `CandidateStore`, `SkippedJobStore` ports | Confirmed at `ports.py:56,121,165,205,217,227` |
| `ProperSearchState` and one combined workflow | Confirmed at `orchestrator.py:149,195`; it is an **8-node** graph, although the docstring says "6-node" |
| `deduplicate_jobs`/`fetch_jobs`/`discover_jobs`/`cleanse_and_rank_jobs` anchors | Confirmed at `discovery.py:89,142,181,204` |
| Matching entry point | Confirmed at `application/matching.py:191` |
| Tailoring generate/repair/package anchors | Confirmed within `application/tailoring.py:45,455,515`; one content repair plus one possible quality repair |
| `TailoringDelta`/`ResumeQualityReport` | Confirmed at `domain/tailoring.py:557,625` |
| Known-field/fill/retry anchors | Confirmed at `form_filler.py:422,729,866,1241`; `domain/application.py:482` |
| JSON stores and procedural credential vault | Confirmed; no SQLite; Fernet vault with keyring master key (`credential_vault.py:29-133`) |
| Ollama client and invoke | Confirmed at `ollama_client.py:56,158-190` |
| Web composition/run manager ack/replay | Confirmed at `composition.py:84`, `run_manager.py:132,616,640` |
| REST/SSE routes | Confirmed at `web_api.py:290-388` |
| Architecture guards at cited lines | Confirmed at `test_architecture_boundaries.py:31,49,73,89,111` |
| Frontend React 19, no Electron | Confirmed in `frontend/package.json`; Electron absent |
| CI Python 3.11/3.12, Ruff/pytest only | Confirmed at `.github/workflows/ci.yml:13-26` |
| Baseline green | **Not confirmed.** 9 failures as recorded in §1.2; no source correction applied |

Corrections/limits to the seed:

- `ProperSearchState` docstring says "6-node", but the builder registers 8 nodes (`orchestrator.py:615-622`).
- Seed says "existing APIs, SSE ack/replay ... valuable preservation targets"; the implementation confirms ack, replay, snapshot-on-gap and critical retention, but uses a direct `RunManager` list rather than an EventBus.
- Seed says "migration needed" for JSON stores; the current code uses JSON exclusively and has no migration layer.
- `schema_version`/`revision` are absent from `Candidate`; only `StoredCandidateProfile.parser_version` exists.
- No `SkillRelation`, `SkillExperience`, qualification resolver, `BlockerPolicy`, `EventBus`, `Pydantic Settings`, `TailoringGraph`, `ApplicationGraph`, `sqlite3` or Notion integration exists in `src/`.

## 5. Acceptance coverage mapping (A01–A24 / AC01–AC49)

Status is evidence coverage only. `PRESENT` means the observable behavior exists in current code/tests; `PARTIAL` means some required behavior exists but the approved contract is not fully represented; `MISSING` means no implementation/test evidence was found; `UNKNOWN` means evidence could not be verified safely.

| Decision / AC | Status | Current evidence and gaps |
|---|---|---|
| A01 / AC01 | PARTIAL | Local loopback, no signup/cloud, one active `RunManager` run (`run_manager.py:132-196`). Candidate storage is multiple profiles keyed by résumé hash, not a single revisioned aggregate. |
| A02 / AC02 | PARTIAL | Inward layer imports enforced by `test_architecture_boundaries.py:31`; domain has no SQL/LLM/browser imports. Current packages are the legacy five layers, not DDD modules; no cross-module public-contract layer exists. |
| A03 / AC03 | PARTIAL | Python/FastAPI/Uvicorn, React/TypeScript, Ollama, LangGraph, Playwright, JobSpy, MCP present (`pyproject.toml`, `package.json`). No Electron shell or dependency; entry point is the web launcher. |
| A04 / AC04–AC05 | MISSING / PARTIAL | No SQLite, DDL, migrations, WAL or repository contracts. Artifact containment and `0600` JSON writes exist (`run_manager.py:664`, persistence files). |
| A05 / AC06–AC09 | PARTIAL | Candidate aggregate, direct projects/achievements/outcomes, interests, learned answers (`candidate.py:556-626`). No `schema_version`/`revision`, no revised-master merge, no affected-match invalidation on interest change; profiles keyed by résumé hash instead. |
| A06 / AC10–AC12 | PARTIAL | `Skill` variants/equivalence/initialism matching (`candidate.py:319-363`), relatedness requiring review, years from non-overlapping intervals. No canonical catalog, typed relations, dated `SkillExperience` or pure Qualification Resolver; no 50% coverage gate. |
| A07 / AC13–AC14 | PARTIAL | Whole discovery/dedupe/eligibility/rank completes before tailoring (`orchestrator.py:219-368`); Indeed priority and distinct-vacancy preservation. One scrape pass only; no two expansion passes or adjacent-title/related-role expansion (`discovery.py:181-202`). |
| A08 / AC15 | PARTIAL | APPLIED and SKIPPED exclusion before matching/LLM (`discovery.py:204-250`); canonical URL and applied fingerprints. Skipped records are URL-keyed only, with no provider alias/fingerprint identity; aliases can evade exclusion. Permanent history is a JSON upsert. |
| A09 / AC16–AC18 | PARTIAL | Eligibility and deterministic scoring exist (`application/matching.py:87-235`). Values differ from A09: 80/20 skill weights, 20/75 cutoffs, any experience shortfall becomes review, no 50% coverage gate, no 2-year tolerance, no 60 threshold, no versioned scoring policy. |
| A10 / AC19–AC21 | PARTIAL | One tailoring generation, one targeted content repair, deterministic 8-metric QC, one-page PDF verification, cover-letter validation (`tailoring.py:515-592`, `domain/tailoring.py:625-754`). Cover letter is optional/degradable; no shared single request for delta+letter (separate calls). |
| A11 / AC22–AC26 | MISSING | One active run and one sequential job loop (`run_manager.py:132-196`, `orchestrator.py`); no two Application Workers, no tailoring worker pool, no ready queue, no shared synchronized batch, no dynamic target shrink. |
| A12 / AC27–AC29 | PARTIAL | One combined 8-node `StateGraph` with `MemorySaver` and 38-entry serde (`orchestrator.py:195-625`). No TailoringGraph/ApplicationGraph split, no native ToolNode fallback (form filler uses a structured LLM plan), no two-worker liveness. |
| A13 / AC30–AC31 | PARTIAL | `LLMClient` port and `OllamaLLMClient` adapter; one `asyncio.Lock` serializes calls; schema repair (`ollama_client.py:56-190`). No central gateway/queue, priority policy, cancellation contract or fake-provider substitution test at a gateway boundary. |
| A14 / AC32–AC35 | PARTIAL | Hard PII, EEO, work auth, background willingness, referral/obligation, compensation and learned answers are deterministic (`domain/application.py:482-694`); auth gate and email verification exist; blockers abort. No central pure `BlockerPolicy`, no table-driven decisions, no explicit skip/ask policy object. |
| A15 / AC36–AC37 | PARTIAL | `review_submission` interrupt and no submit tool (`orchestrator.py:513-535`, boundary test). UI shows "Mark submitted" self-attestation plus retry/skip (`Review.tsx:131-175`); no exact two-action Submit/Revise contract and no approval binding to document/answer revisions. |
| A16 / AC38 | MISSING | Skip records exact reason and advances the queue; no deletion of that job's generated résumé (grep found no such unlink), no slot/worker release because no worker pool exists. |
| A17 / AC39–AC40 | PARTIAL / MISSING | `RunSnapshot.job_summaries` and processed/quota counts exist (`run_manager.py:694-737`). No end-run report generator, no all-jobs career gap analyzer, no three-project LLM call, no Notion integration. |
| A18 / AC41–AC42 | PARTIAL | REST commands and SSE with monotonic seq, `Last-Event-ID`, ack idempotence, gap snapshots, critical retention and disconnect-not-cancel (`run_manager.py:551-662`, `web_api.py:341-388`). No typed in-process EventBus; publisher is the manager list. No session identity beyond same-origin guard. |
| A19 / AC43 | PRESENT | Single `build_web_app()` composition root constructs concrete adapters and injects them (`composition.py:84-180`); no DI framework/BaseRepository; graph factory; shutdown cancels run and closes browser (`run_manager.py:263-270`). |
| A20 / AC44–AC45 | PARTIAL | Retry ladder max 3 with backoff, blocker/auth abort, retry exhaustion (`form_filler.py:1241-1325`). No submission action to verify; `SUBMISSION_UNKNOWN` does not exist; lost-run marker distinguishes a lost run but no unresolved-attempt record. |
| A21 / AC46 | PARTIAL | Credentials encrypted with Fernet; master key in OS keyring; `0600` vault (`credential_vault.py:29-133`). Not direct per-account Keychain storage; a passphrase fallback exists; SQLite references do not exist. |
| A22 / AC47 | MISSING | No Pydantic Settings; env vars are read directly in several modules; no centralized validation of worker/model/threshold/timeouts/approval/MCP limits. |
| A23 / AC48 | PARTIAL | 23 backend modules (392 collected: 379 pass, 9 fail, 4 deselected), 17 frontend files/112 tests, architecture guards (`test_architecture_boundaries.py`), five documented gates. No SQLite/integration level, no two-graph workflow tests, no CI frontend/compileall/reviewer gates; baseline is red on 3.12. |
| A24 / AC49 | PARTIAL | `redact_secrets()` and logging filter (`redaction.py:30-82`); per-run log handler streams redacted messages (`run_manager.py:46-53`); no rotation, no benchmark contract, no monitoring framework. |

## 6. Unknowns and missing evidence

- **Checkout identity:** no `.git`, branch, base SHA or diff. All line anchors are for the current working tree only; drift cannot be measured.
- **Runtime data:** no archive, no `data/`, no candidate/user records. Actual `.env` values were not read, so model names, timeouts and any local overrides are unverified.
- **Live integrations:** no Ollama model was called; no Playwright browser binary was installed; no Gmail/iCloud MCP session, Keychain read, ATS navigation, CAPTCHA, account creation or submission was exercised.
- **Frontend visuals:** the React tests and build pass, but no rendered desktop/mobile inspection was performed in this stage.
- **Acceptance evidence:** the table in §5 is code/test evidence coverage, not execution of the A01–A24 acceptance behaviors. Several behaviors cannot be observed without the deferred runtime/migration work.
- **Baseline defects:** the 8 eager-annotation failures are Python-version-sensitive; they pass on 3.15 and fail on 3.12/CI. The 0.15 s architecture test is wall-clock-sensitive and passed in isolation.
- **Seed fidelity:** the seed's structural claims were largely accurate; its "green baseline" implication and "6-node" docstring were not. The archive named in `docs/project/source-notes.md` is not present, so the archive snapshot cannot be re-compared.
- **No recommendations or design decisions are made in this document.** Design gates remain unopened.

## 7. Stop point

Mission 1 is complete for the current checkout. The next permitted action is a fresh-context design stage using `prompts/02-design.md`, provided the owner authorizes design and accepts the recorded baseline limitations.
