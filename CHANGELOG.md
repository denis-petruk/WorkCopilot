# Changelog

Every meaningful change to `job_automation` is recorded here with **what** changed, **why** it was needed, and **how** it was verified. New features follow strict TDD: a failing test is written first, and tests are never altered to force a broken implementation to pass.

---

## Stage 36c: Run-3 live-audit docs sync & developer onboarding guide

- **Changed**: added [`docs/README.md`](docs/README.md) (human-first role-based reading paths and full docs index) and [`docs/project-status.md`](docs/project-status.md) (current snapshot, Mermaid failure-cascade and JD-cascade diagrams, severity impact matrix, issue-by-issue root causes with 5 solutions per defect for `R3-F1`–`R3-F23`, and Stages 37–42 recovery roadmap); added current active decisions summary (`§0`, `R3-D1`–`R3-D6`) to [`docs/decisions.md`](docs/decisions.md); refreshed [`README.md`](README.md), [`docs/known-issues.md`](docs/known-issues.md), [`docs/runbook.md`](docs/runbook.md), [`docs/demo-command-map.md`](docs/demo-command-map.md), [`docs/testing-benchmarks.md`](docs/testing-benchmarks.md), [`docs/architecture.md`](docs/architecture.md), [`docs/product.md`](docs/product.md), [`docs/workflow.md`](docs/workflow.md), [`docs/persistence.md`](docs/persistence.md), [`docs/acceptance-matrix.md`](docs/acceptance-matrix.md), [`docs/api-events.md`](docs/api-events.md), [`docs/source-notes.md`](docs/source-notes.md), [`docs/history.md`](docs/history.md), and [`docs/development-process.md`](docs/development-process.md). Docs only, zero `src/` or `tests/` edits.
- **Why**: bring the entire `docs/` folder up to date for both humans and automated maintainers after Stages 33–36b and Live Owner Run 3, removing stale `Stages 1–4`/Playwright/absent-component notes.
- **Verified**: `pytest` doc-conformance & architecture checks + `python3 scripts/guard_core.py --audit-j` PASS.

---

## Stage 36b: product docs sync (hybrid Auth/Form)

- **Changed**: `docs/decisions.md` (§17 H1–H5), `docs/security.md` (primary email-code rows, 3-level field matrix), `docs/product.md`, `docs/workflow.md`, `docs/architecture.md` and `docs/known-issues.md` (R2-F rows reconciled to evidence; Blocker policy deferred to a separate future ticket). Docs only, no code change.
- **Why**: product docs still stated the blanket "model only reads/writes text" and "Sign-in MFA, including email" rules that the hybrid Auth/Form design supersedes, and the R2 rows were stale.
- **Verified**: T1 `pytest -q tests/unit/orchestration/test_run_graph_topology.py -k workflow`; T7 `pytest -q tests/benchmarks/test_pipeline_benchmark.py -k docs`; T8 `git diff --stat -- src tests` empty; T9 `python3 scripts/guard_core.py --audit-j`, G2 and `bench all` 7/7.

---

## Stage 36 — Site login, MCP mail, and bounded form tool loop (`stage-36-site-login-and-mcp-mail`)

### Added
- **Deterministic auth classification & visibility filtering**: `AuthStepKind` (`none`, `sign_in`, `register`, `email_first`, `code_entry`, `secondary_mfa`, `sso_only`), `AuthControl`, `classify_auth_page`, and `is_non_legal_model_target` in `forms/domain/{page,fill}.py`. `ChromePage` filters non-file hidden inputs, keeps `input[type="file"]`, extracts visible auth controls/cues, and exposes `click_auth`, `fill_auth_control`, and `wait_settle` (`hidden_input` fail-closed on invisible controls).
- **MCP mail + IMAP fallback**: `McpMailAdapter` (stdio with `shell=False` and HTTP JSON-RPC 2.0) and `FallbackMailPort` behind `MailPort`, enforcing site-domain scoping and primary login code preference while keeping raw emails and OTPs out of model prompts and traces (`entrypoints/config.py`, `.env.example`).
- **Bounded LangGraph ToolNode loop & open writer**: `LangGraphFormToolLoop` (`orchestration/form_graph.py`) with 11 allowlisted auth/form tools (`0` submit tools, no SQLite checkpointer, `<untrusted_dom>` fence stripping, `max_llm_calls=8`, `max_tool_steps=12`, `max_empty_repeats=3`), `FormOpenWriter` (`infrastructure/llm/form_open_writer.py`, `MODEL_WRITER` at `writer_temperature`), and `SecretVault` + `FormToolbox` (`forms/application/toolbox.py`) behind opaque credential/OTP handles.
- **Native tool-calling transport**: `LLMToolPort` (`shared/llm.py`), `CountingLLMPort.invoke_tools`, `TracingLLMPort.invoke_tools`, `OllamaLLMAdapter.invoke_tools` (through `SerializedLLMPort` / `local_lock`), and `BrowserRunSession` (`entrypoints/_run_driver.py`) keeping one live page open across multi-step login and CAPTCHA pause until `finally`.

### Fixed
- **Sign-in vs. registration & hidden password traps (`R2-F9`)**: `email_first -> sign_in` flows classify visible controls and reuse existing Keychain + `AccountStore` credentials instead of switching to registration or touching hidden password inputs; secondary 2FA (`MFA`) and `sso_only` fail closed and skip with zero model/mail calls.
- **Legal, consent, and hard-PII protection**: `FormToolbox` enforces `_sensitive`, `hard_pii_category`, and profile-owned answer precedence with `0.0` legal override rate and zero hard-PII prompt exposure.

### Changed
- `FormService` preserves existing defaults (`tool_loop=None`, `open_writer=None`) and `FORM_VERSION == "form-answers-v3"` remains pinned; `bootstrap.py` wires `LangGraphFormToolLoop`, `FormOpenWriter`, and `FallbackMailPort(McpMailAdapter, ImapMail)` when enabled.
- Benchmarks: `04-forms` gains 8 auth/tool-loop cases per split and `07-run` (`gated-v1.json`) gains `--no-submit` login/registration-to-filled-form e2e cases (`auth_route_accuracy == 1.0`, `hidden_password_fills == 0`, `missing_answers == 0`, `legal_override_rate == 0.0`, `secret_leaks == 0`, `calls_per_item <= 10`).

### Verified
- Red-first per feature step (`S1`–`S4`) and offline benchmark suite (`S5`); unit, integration, architecture, and benchmark suites pass (`7/7` `bench all --update-docs`).

---

## Stage 35 — Run reaches a Greenhouse form (`stage-35-run-reaches-greenhouse-form`)

### Added
- **Form site per posting**: each screened posting is labelled `greenhouse`, `lever`, `ashby`, `workday`, `smartrecruiters`, `indeed`, `external:<host>` or `unknown`, from the hostname of its apply URL only (pure function in `jobs/domain/sites.py`, no calls). Shown in the terminal (`site=`) and in `report.json` (`form_site`, `form_site_landed`). Traces carry the kind only (D1, D2, D12).
- **Opt-in site filter**: `RUN_FORM_SITES` (env) or repeatable `run --form-site <kind>` (the flag overrides the env). Filtered postings are reported `site_filtered`, are never persisted and cost no fetch (D3, D4). An invalid value exits 2 with `config:form_site_invalid`.
- **`--no-submit`**: `run` stops at the final review as a cancel, before `SubmitLedger.reserve`, with 0 clicks (D13).
- **Run report**: `loop_stop` and per-outcome `counts` (D6).

### Fixed
- **One loop predicate**: `loop_continues` is shared by the `record` node and the edge, so a parked posting no longer stops the loop before `RUN_MAX_POSTINGS` is reached. The run-2 stop after a gate park is not reproducible in the graph; its cause is unconfirmed (D5, R2-F3).
- **Preferred and range years**: years in a preferred-only sentence are ignored and a range uses its lower bound, so required minimums still skip. `MATCHER_VERSION` is bumped and stored `hard_years` skips are re-evaluated (D7, D8, R2-F4).
- **`status_mismatch` scope**: the flag is sentence-scoped, so "(expected 2026-12)" lines and completed coursework no longer flag a valid student timeline. Real completion claims on an expected credential still park (D10, R2-F5).
- **Apply URL**: `Job.apply_page` opens the employer apply URL through the shared `employer_apply_url` helper (D18).

### Changed
- `GRAPH_VERSION` is bumped for the new `RunState` fields `form_sites` and `no_submit`; older checkpoints are refused with `run:resume_incompatible` (D14).
- Pinned test values changed by value only, each citing D5, D6, D8, D14 or D16. The `03-tailor` `status_mismatch` pin is unchanged.

### Verified
- Red-first per step; unit, integration and entrypoint suites pass, and ruff and mypy pass on touched code (see `docs/features/stage-35-run-reaches-greenhouse-form/verify.md`).
- Offline end-to-end Greenhouse fill with `--no-submit`: 0 missing answers and 0 submit calls (S35-04).
- The live operator check (S35-05) is pending an owner run.

---

## Stage 34 — Whole-page form answers and validation (`stage-34-whole-page-form-answers-and-validation`)

### Changed
- **One whole-page answer call per form page** (`form-answers-v3`): the answerer receives every non-hard-PII field with its options and required flag, the candidate profile, résumé text and posting summary in one request, trimmed to fixed character caps (`PromptCaps`) within `num_ctx` 16384 with a 4,096-token output cap. Pages whose fields are all resolved in Python make 0 calls (R2-F16, D1, D3, D13).
- **Deterministic profile resolver**: sponsorship and work authorization come from confirmed profile authorizations for the country named in the question (or the posting country). No entry for that country means "requires sponsorship"; a negative answer needs a confirmed entry that needs no sponsorship. No profile parks the legal fields. Country, region, city, previous employment, preferred name and learn-source answers are set in Python (R2-F17, D6–D11).
- **Option validation**: every choice answer must match an exact `field.options` entry (stage-33 D9 rule); a non-option value is dropped and never reaches the browser. Resolver-owned answers always win over model output (D5, D6).
- **Pronouns**: `ApplicationProfile.pronouns` is optional and saved once through the candidate repository when unset. The interactive `run` asks once per profile; non-interactive runs never prompt (D11, D12). Old candidate JSON without the key still loads.
- **Privacy**: hard-PII fields are excluded from the page request, and the form trace (`form_page_answers`) records counts and reason codes only (D16, D17).
- **Benchmark**: `04-forms` gains Greenhouse-scale cases (about 20 fields) and metrics for calls per page, option validity, false sponsorship "No", hard-PII exposure, false MISSING on profile fields and pronoun asks; dataset `04-forms-v4` (D15).

### Verified
- Red-first per step (see `docs/features/stage-34-whole-page-form-answers-and-validation/verify.md`). Unit and integration suites pass, ruff and mypy pass on touched code.
- Benchmark metrics are recorded by `bench all --update-docs`; `history.csv` has `form-answers-v3` rows.

---

## Stage 33 — Form DOM ids and dropdowns (`stage-33-form-dom-and-dropdowns`)

### Fixed
- **Stable form field ids**: `ChromePage` writes `data-ja-id="f<seq>"` from a per-document counter that is never reused, so a widget inserted between snapshots no longer collides with another field. A duplicate id raises a value-free `PageError` (`field_ambiguous`) instead of a strict-mode error (R2-F11, D1/D2).
- **aria-labelledby labels**: labels given by `aria-labelledby` are read, so fields no longer reach the model unlabelled (R2-F14, D3).
- **Custom comboboxes (react-select)**: comboboxes are probed for options during snapshot (bounded wait, Escape always sent, per-element cache, budget of 30 probes or 15 s). Options with 1 to 500 entries make the field a `select`; otherwise it is filled by type-and-pick. Selection clicks the option by index and verifies the shown value (R2-F15, D4/D5/D7/D8). New value-free codes: `option_not_found`, `option_not_selected`.

### Changed
- `FieldKind`, `FormField` and the prompts are unchanged. Widget kind and visibility stay adapter-private. Field ids are per-document and ephemeral; nothing persists them.
- Benchmarks: 04-forms gains combobox, aria-labelledby and dynamic-widget cases (`dropdown_option_accuracy`, `empty_label_count`, `unique_id_rate`); the 04-forms dataset is bumped and the existing cases are unchanged.

### Verified
- Red-first per step; the red evidence is in `docs/features/stage-33-form-dom-and-dropdowns/verify.md`. 7/7 offline bench suites pass with `bench all --update-docs`.

---

## Fix run-2 — safety and hardening (`fix-run2-safety-and-hardening`)

### Fixed
- **Browser errors no longer leak values**: `ChromePage` maps every Patchright call to a value-free `PageError` (`browser_error`, `browser_timeout`, `target_closed`) with no `__context__` or `__cause__`, so a typed password never reaches a traceback, log or trace (R2-F7, D1/D2).
- **Browser errors in `form_fill` end as `failed`**: the run facade records `PageError` as `failed` and keeps prior outcomes in `report.json`. `run --resume` re-runs the node; account registration saves the generated credential before the register click, so a resume does not register twice (R2-F8, R2-F10, D3/D4).
- **MODEL_FORM preflight**: a forms-enabled `run` or `run --resume` with `MODEL_FORM` unset exits 2 with `config:model_form_unset` before any JobSpy search or LLM call (R2-F12, D5).
- **Ollama error detail**: a non-404, non-overflow status keeps its prefix and appends one line of Ollama's detail (control characters stripped, at most 160 characters). `invalid model name` now reaches the operator (R2-F13, D6).
- **Report rows**: a precheck-parked row keeps its stored `reason` and `detail`; `report.json` holds one entry per `job_key`. A later duplicate never replaces an earlier row (R2-F1, R2-F2, D7/D8).
- **hard_pii in forms**: `date_of_birth`, SSN/SIN, passport, government ID and clearance fields are never sent to `LLMPort` (0 model calls). The classifier widens `_HARD` (word-bounded `sin`, `ssn`, `gov id`, and so on) and `LLMFormAnswerer` raises `HardPiiBlocked` before building a request (`security.md` §3, D9, D14).

### Changed
- `PageError` is a plain exception in `forms/ports.py`; the run facade's typed-error set includes it. Prompt versions are unchanged (`FORM_VERSION` unchanged, no prompt text change).
- Benchmarks: new synthetic cases for browser-error capture and hard_pii bypass in 04-forms and 07-run; the 11-pipeline duplicate-precheck pins follow the duplicate rule (D7 amendment). Dataset ids follow the versioning convention (D13).

### Why
- A vendor error printed the typed value, a missing `MODEL_FORM` failed only after a full search, and a DOB field could reach the model. Each is a safety or correctness bug found in run 2 (`docs/runs/run-2-audit/findings.md`).

### Verified
- Red-first tests per step, with the red result recorded per step (see `docs/features/fix-run2-safety-and-hardening/verify.md`). Value-only test edits cite the decision they follow.
- Last recorded gate results in `verify.md`: targeted and full pytest, ruff and mypy green; `bench all` 7/7 PASS. The stage-end gate rerun is recorded in `verify.md` at Stage 5.

---

## Stage 32b — Run-2 audit and docs (docs only)

### Changed
- **Docs**: `docs/workflow.md` and `docs/product.md` no longer state as settled what the first form-on operator checks disproved. Dropdowns, automatic login, automatic reach of the form and parking after a browser error before submit are qualified and link `docs/known-issues.md` (R2-F7 to R2-F18). Operator-check outcomes are quoted only as the checks were run.
- **Known issues**: run-2 findings `R2-F1` to `R2-F18` added as open rows with target tickets 33–36 or the later report and PDF fixes; run-1 rows F41 and F43 reopened as `R2-F8` / `R2-F10`.
- **Run-2 audit**: `docs/runs/run-2-audit/audit.md` records what changed since run 1, the run-1 finding status and the direction (33 form-dropdowns, 34 run-reaches-form, 35 form-failure-safety, 36 site-login, then PDF and report fixes).
- **Queue**: tickets 33–36 added as `planned` rows in the delivery queue; row 32b kept.

### Why
- Run 2 showed that no form run has succeeded yet. Docs that presented the form stage as working would mislead the next operator check, so the claims are qualified and each one points to the open finding.

### Verified
- Docs only: no path under `src/` or `tests/` changed. Shell checks for the qualified claims, the changelog entry and the queue rows were run red before the edits.
- Full G1–G3 and `bench all` run at the phase boundary; benchmark refresh files are unchanged by this entry.

---

## Stage 31 — LangGraph run graph, phase 4 (run-state hygiene, report and trace fixes)

### Fixed
- Fix: `run` no longer fails when RUN_MAX_POSTINGS is above 5; the run caps it at 5 (D19).

### Changed
- **Stale thread**: a thread that waits at `resolve_select` with no parked posting left is ended cleanly on `--resume`; a thread with resumable work is never deleted.
- **Report counters**: `model_calls` is the number of model calls dispatched (`CountingLLMPort.dispatched_calls`, held by the run's own ports); a job-model or digest cache hit adds 0. Posting detail carries the matched/missing summary; `facts_dropped` is `None` (not reported) until the gated writer carries the brief's count, never a fake 0.
- **Trace rows**: tailoring trace rows carry `trace_id` (uuid4), `prompt_version`, `node`, `run_id` (set by the graph's tailor node, ids only), a `Z` timestamp and an object `trace_meta` of counts. A cache hit writes a `tailor.cache_hit` row with event metadata only (ids, `prompt_version`, timestamp; no counts, no field values). `writer_raw.json` is written for fresh drafts.
- **Email label**: a form label with a non-breaking space (`Email address\xa0*`) is normalised before matching; `test_email_label_nbsp_fills_the_stored_email` shows the stored email is filled (synthetic data).

### Decisions
- **P4-F6, owner option b**: the resume metric is counted per process. A fresh process and each resumed process count their own model calls, so a resumed posting's `calls_per_posting` is no longer a delta against the fresh run. The resume bound in `tests/benchmarks/test_pipeline_resume_cases.py` (line 53) is now `<= MAX_CALLS_PER_POSTING` (2, the `max_calls_per_posting` gate) instead of `<=` the fresh-run mean. Value-only change; no test deleted.

### Verified
- Full G2 1322 passed; ruff and mypy clean; `test_edit_check` WEAKEN 0.
- `bench all --update-docs --ticket stage-31-langgraph-run` 7/7 PASS (11-pipeline resume cases: `repeated_calls_after_resume` 0, no-redo check passes; a fake repeated-extract row fails it).
- Operator check (live Ollama, browser, owner): pending (local, owner).

---

## Stage 31 — LangGraph run graph, phase 3 (resume, outcomes, resolution)

### Changed
- **Resume** (`run --resume [run_id]`): the graph checkpoints to `<app_data_root>/run-state.db` (`SqliteSaver`, file `0600`, directory `0700`, never in git; outside migrations). A restart continues from the last checkpoint with 0 search, extraction and writer calls; a checkpoint from another `graph_version` is refused (`run:resume_incompatible`), none found is `run:no_unfinished`, a second run is `run:locked`.
- **Posting outcomes**: migration `0006_posting_outcomes.sql` adds `posting_outcomes` and `submit_attempts`; read rule: any `applied` row wins, else the latest row, else the legacy `pipeline_postings` row. A legacy `tailored` row reads as `parked`; a version-dependent skip is re-evaluated when the extractor, matcher, catalog or profile stamp changed.
- **Failures**: an error records the current posting `failed` with its reason and the report keeps skips and outcomes; `--resume` re-runs the failed node with the recorded documents (cap 3 retries, then parked `RETRY_LIMIT`). A document whose sha256 differs is recorded `failed/artifact_mismatch`, never filled or clicked, and the next `--resume` ends the thread with `no_postings`.
- **Resolution inside `run`**: after the ranked loop, `resolve` lists parked postings of this and earlier runs; selected ones reopen with their recorded documents (no writer call); only postings marked `x<n>` are closed; the rest stay parked. `ResolveService` gains `pending`/`questions`/`close` and keeps `run`.
- `run_max_postings` setting (default 3, 1..5) moves on to the next ranked posting after a park.

### Verified
- `bench 11-pipeline` resume_accuracy 1.0, repeated_calls_after_resume 0; `bench 05-resolve` and `04-forms` PASS.

---

## Stage 31 — LangGraph run graph, phase 2 (interrupts)

### Changed
- **Interrupts in the run graph** (`orchestration/run_graph.py`, `orchestration/run_edges.py`): CAPTCHA, document review and final review pause the graph with `interrupt`; the terminal handler (`entrypoints/_run_driver.py`) answers them. The form is filled once and continues from a cursor (`FormCursor`, `FillStep`, `SubmitStep` in `forms/application/service.py`); the existing callback entry stays as a facade.
- **Submit is gated**: `submit` clicks only after an owner approval at final review and a `SubmitLedger.reserve` on `sha256(run_id|key|submit)`; a second dispatch never clicks.
- **Caps**: CAPTCHA deadline 900 s then parked `CAPTCHA_TIMEOUT`; review changes or revisions beyond 3 then parked `REVIEW_LIMIT`.
- **Ctrl-C** at an interrupt reports `stopped=paused` with a `report.json`; EOF at a review cancels that posting (not recorded) without an error.
- **07-run** runs the gated `TailoringService` path through the graph (scripted handler); dataset `07-run-v3` with gated cases (gate passed, gate parked, owner revise, final review changes). OQ2 is closed.
- `docs/workflow.md` documents the interrupts; the run diagram is regenerated from the compiled graph.

### Not changed
- Checkpoint persistence (`SqliteSaver`, resume), the posting outcome store and resolve split are phase 3. Benchmarks `04-forms` (captcha recall 1.0, resume correct 1.0) and `11-pipeline` are unchanged.

---

## Stage 31 — LangGraph run graph, phase 1 (no behavior change)

### Changed
- `run` executes as one LangGraph state graph (`orchestration/run_graph.py`) over the existing steps: `fetch_page`, `score_posting`, `rank`, `tailor`, `form`, `record`, `report`. Edges are pure functions in `orchestration/run_edges.py` (stdlib only); Python decides every route. `run_pipeline` keeps its signature and `RunReport`.
- `langgraph` and `langgraph-checkpoint-sqlite` are pinned to their current majors in `pyproject.toml` and `uv.lock`.
- `docs/workflow.md` run diagram is the `get_graph().draw_mermaid()` output of the compiled graph; `docs/architecture.md` documents the `orchestration/` package and the LangGraph import rule; `docs/decisions.md`: `A12-R24` -> `A`, `A12-S11` -> `S`.

### Not changed
- Interrupts (CAPTCHA, document review, final submit), `SqliteSaver` resume and the posting outcome store are phases 2 and 3 of this ticket.
- Benchmarks: `11-pipeline` and `07-run` metrics equal the last `benchmarks/history.csv` rows (`route_accuracy` 1.0, `calls_per_posting` unchanged).

---

## Stage 30 — Document gate

### Changed
- **Hard flags are gated before the form** (A10-R30, D1–D8, D13–D17): wrong-employer project attribution, gap admission, date mismatch and other hard document flags get one targeted revision. A hard flag that survives the revision parks the posting before the form, and no browser opens. Soft flags never block. Owner approval at document review is unchanged.
  - *Why*: a letter with an unsupported claim reached the form in run 1.
- **Attribution, gap and date checks** (S30-01 to S30-03, D9–D11): project attribution, admitted gaps and out-of-range dates are checked deterministically in Python.
- **Letter and résumé consistency** (S30-07, D12): a letter that names a skill missing from the final résumé is shown as a soft flag at document review.
- **Gate records** (S30-05, S30-06, D17, D18): the report lists flags and gate outcome per posting. The writer's raw draft and revision are kept in a private `writer_raw.json`.

### Not changed
- No schema or migration. The writer prompt and `tailoring-draft-v4` are unchanged.
- Rollback: the bootstrap tailor step returns files only, which turns the gate off.

---

## Stage 29 — Writer brief: posting asks, relevance-cut evidence, alias-aware grounding, prompt v4

### Changed
- **Writer brief carries the posting's asks** (S29-01, D1–D3, D16): requirement lines, duties, non-skill asks, degree and years reach the writer; offer and equal-opportunity lines are filtered out.
  - *Why*: duties and non-skill asks were dropped before the writer saw them, so the letter did not address them (F13, F16).
- **Relevant profile facts survive the cut** (S29-02, D4): facts are scored against requirement lines and duties; the lowest-scored are cut, with the master summary and best coursework and certification pinned.
  - *Why*: list-order cutting removed the strongest coursework and certification (F14, F15).
- **Caps re-derived** (S29-03, D7): posting and facts caps and the writer input limit are sized so the full output budget still fits.
- **Letter and bullet grounding** (S29-04, S29-05, D5, D6, D8): the confirmed full profile is the allowed set, and bullets may use an alias or family name of a tool in their cited fact. Tools absent from the whole profile are still flagged.
  - *Why*: true unselected skills were dropped from letters, and alias bullets were removed (F19, F22).
- **Trace counts dropped bullets** (S29-05, D9, D15): the writer trace record gains one integer key, `bullets_dropped`. The hook is fail-open.
- **Prompt `tailoring-draft-v4`** (S29-06, D10, D11): `TAILORING_VERSION` moves to `tailoring/domain/documents.py`, the writer uses a chat prompt template, and the rules address explicit asks. Cached v3 drafts regenerate.
  - *Why*: explicit asks were ignored (F35).
- **Benchmark `03-tailor`** (S29-07, D13): new `brief_recall` and `bullets_kept` gates and new cases; history columns unchanged.

### Not changed
- No schema or migration. `PostingAsks` is in memory only; `result_meta` is not serialized.
- Rollback: revert the stage change set; old trace readers ignore the extra key.

### Verified
- `bench all` 7/7 PASS. `03-tailor` held-out: `brief_recall` 1.0, `bullets_kept` 1.0, `unsupported_claim_rate` 0.0, `invented_detected` 1.0, `calls_per_posting` 1.0.
- Live owner run is pending (local, Denis).

---

## Stage 28 — Match groups: any_of groups, strict years and degree statuses, W3 ranking

### Changed
- **Matching counts requirement groups** (S28-01, D1, D2): `requirement_groups` in `jobs/domain/policies.py` is the single grouping source for `model_requirements` and `match_job`. An `any_of` group is one requirement met by any held term. Coverage = met required groups / required groups.
  - *Why*: a flat per-skill share scored the Fix Network posting at 0.40 although its alternatives were held.
- **Years are strict and checked before coverage** (S28-02, D3, D4, D5): overall `min_years` needs `total_months >= 12 * min_years`. Candidate years are the merged union of all positions, current role up to today, at the lower bound (`total_experience_months`). Undated positions fail closed (`hard_years`). With no background wired, years are `unknown` and nothing is skipped. Production wiring is pinned by a test (`_candidate_background`).
- **Degree and years alternatives** (S28-03, D6–D9): the degree ladder is diploma < bachelor < master < doctorate, and a bare "degree" is bachelor. An alternative stating the same years as `min_years` is `met_by_alternative` when the degree side is met (`met` or `met_expected`). An unverifiable alternative gives `unknown`. Degree is never a skip.
- **`match.json` shape** (S28-04, D16): `matched`, `missing`, `years` and `degree` are filled on every result, including skips. `unchecked` is removed. `coverage` stays 0.0 on country, visa, clearance and years skips.
- **Ranking by W3** (S28-05, D10, D11): `rank` orders by required group coverage, then preferred coverage, then more met required groups, then batch order. Closes P02: the 2:1 weights (W1) are rejected. The scheme comparison is reproducible through `PipelinePorts.rank_scheme`.
- **Benchmark `11-pipeline`** (S28-06, S28-07, D12–D14): new `candidate.years`, `candidate.education` and `match` case keys, `tailored_index` as the `rank_accuracy` label (gate 1.0 held-out), and 13 new cases (5 tuning, 8 held-out; five rank cases per split).
  - *Verified*: 11-pipeline accuracy 1.0, `rank_accuracy` 1.0, calls per posting 1.147 on the new history row (from the new two-posting rank batches only); pre-existing held-out cases stay at 0.9048 (`test_existing_cases_calls_unchanged`). Scheme comparison W0 0.6, W1 0.6, W2 0.8, W3 1.0, W4 1.0 on both splits; default W3.

### Not changed
- No prompt version changed (`job-model-extract-v7` stays), so `docs/prompts.md` has no new row.
- No SQLite or cache schema change. `JobModel`, `job_model_cache` and `PostingOutcome` are untouched. A09-S11 text is unchanged (D15 reads "required-skill coverage" as required group coverage).
- Old run folders keep `unchecked` in `match.json`; nothing reads `match.json` back.
- Rollback: revert the stage commit; caches stay valid.

---

## Stage 27 — Extraction v7: verbatim qualifications, duties, non-skill alternatives, generic-name rejection

### Changed
- **Job extraction moves to `job-model-extract-v7`** (F1–F6):
  - *What*: qualification lines of headed chunks and verified unlabeled lines fill `requirements` verbatim. Responsibilities fill `duties` (20 lines and 2000 characters, whole lines). Non-skill items (degree, experience, portfolio, and similar) carry `any_of` alternatives. Generic names are rejected, domain phrases become `domain` requirements, and duty-only or preferred-block skills move to preferred. Company Description goes to `about_company`, and Job Summary is discarded. The validity gate counts model-derived content only, with at most two calls per JD.
  - *Why*: v6 dropped verbatim qualification lines and responsibilities, let generic phrases and duties reach required skills, and lost degree alternatives. Section chunking also misfiled summary prose.
  - *Verified*: `tests/infrastructure/llm/test_job_model_prompt_v7.py`, `test_job_model_requirement_lines.py`, `test_job_model_duties.py`, `test_job_model_preferred_moves.py`, `test_job_model_generic_names.py`, `test_job_model_non_skill_alternatives.py`, `test_jd_chunking_company_summary.py`, `test_job_model_call_budget.py`, `tests/unit/jobs/test_pipeline_model_requirements.py`.
  - `model_requirements` takes a skill's evidence quote from `requirements`, then from `duties` (a duty-only skill quotes its duty line); v6 models are unchanged.
- **Benchmark `16-extraction` gains v7 metrics**: seven synthetic v7 cases in the corpus; the new `requirement_line_recall`, `duty_recall`, `alternatives_kept`, `generic_names` and `any_of_accuracy` metrics are part of the pass rule.
  - *Verified*: `bench all` (held-out run, 2026-12-13): 16-extraction PASS (held-out evidence_verbatim 1.0, `any_of` accuracy 1.0, requirement-line recall 1.0, duty recall 1.0, alternatives kept 1.0, generic names 0, calls per item 1.0115, failure rate 0; 7 of 7 v7 cases held-out); 02-match `facts_final` 0.8132 (no regression against the recorded 0.8132); 11-pipeline PASS.
- **Trace**: the existing `extract_job_requirements` event gains integer counts only (`requirements_n`, `duties_n`, `non_skill_n`, and the refine and drop counts). No text is logged.

### Not changed
- No consumer changes: `policies.py`, `match_job`, the writer and prescreen are unchanged.
- Rollback: revert the stage commit. v7 run-folder `job.json` files carry new fields that the v6 reader rejects, so re-extract or discard those run folders.

---

## Stage 26 — Skill catalog: aliases, implied skills, skill cleaning, project stack lines

### Changed
- **Skill names are cleaned and de-duplicated when a CV is loaded and before the master CV is saved**:
  - *What*: the skills-section category overrides the model's category for every skill that section names. Non-skills (generic nouns, dotted identifiers such as `Task.WhenAll`, interface names, plural acronyms, over-long strings) and course titles are dropped unless the catalog knows them. Equivalent names (for example `REST` and `REST APIs`) are stored once, with the supporting entry ids merged. The clean-up also runs on the merged candidate, so an already stored list is repaired on the next reload.
  - *Why*: The stored skill list held non-skills and duplicates (F25), and skill categories were applied only to skills the model had missed (F24).
  - *Verified*: `tests/unit/candidate/test_skill_cleaning.py` (section categories, dropped non-skills, kept frameworks and dotted names, equivalent-name merge, reload collapse, related-only names not merged).
- **Prescreen, match and evidence selection understand aliases and implied skills**:
  - *What*: ownership is resolved through the catalog (aliases and implied skills count; `related_to` never does), and `skill_closure` feeds evidence expansion and the benchmarks. The 60% prescreen rule is unchanged; only the owned-skill input changed. Posting keywords are normalised before lookup.
  - *Why*: Exact case-folded matching skipped postings that the candidate did qualify for (F7).
  - *Verified*: `tests/integration/test_skill_alias_use.py` (alias and implied skills counted, related-only skill stays missing, alias skills selected as evidence); benchmark cases in `02-match` and `11-pipeline`.
- **Project tech-stack lines are kept and rendered on the project title line**:
  - *What*: a plain line under a project heading that lists two or more technologies is stored as `Project.tech_stack` and rendered as `**Name — tagline** · stack`. Bullets, prose, lines with an `@`, URLs or phone-like numbers are ignored. The field is optional; stored v3 candidates load with `tech_stack = None` and render unchanged. Stack items are not added as skills.
  - *Why*: Project stacks were missing from the résumé (F33).
  - *Verified*: `tests/unit/tailoring/test_resume_project_stack.py` (stored and rendered, compatibility with old payloads, prose not taken as stack).
- **The skill catalog seed is upgraded in place on existing databases**:
  - *What*: `ensure_seeded` validates the merged catalog in memory before any write (an invariant error writes nothing); rows are upserted one by one, and a partial write is repaired by the next `ensure_seeded`. It inserts missing skills, appends missing aliases to existing rows, inserts missing relations, and skips an alias already used by another skill. A rerun is a no-op. No migration is needed.
  - *Why*: Existing databases held the old 8-skill, 4-relation seed and never received the new aliases (F10).
  - *Verified*: `tests/unit/skills/test_seed_upgrade.py` (upgrade of the old catalog, idempotent rerun, alias conflict skipped).
- **Résumé renderer version bumped to `resume-render-v3`** (`tailoring/domain/documents.py`): cached résumés regenerate once.
  - *Why*: Stage 25 rule for any `render_resume` output change (F45).
  - *Verified*: `test_renderer_version_digest.py` (value-only pin update to the new renderer version).

### Decisions
- **F17 (commute, relocation and in-person preferences) is recorded, not built**: the preferences belong to the `JobPreferences` aggregate, are asked through the existing end-of-run question batch and the settings command, and are not inferred from the CV. Implementation moved to the F38 ticket, which needs F16. This stage adds no model call and no schema change.
- **No new model calls and no new trace events.** The extraction prompt (`resume-extraction-v11`) is unchanged; candidate `schema_version` stays 3; no database migration.

---

## Stage 25 — Résumé renderer: grouped skills, certification descriptions, Languages section, full locations

### Changed
- **Skills are grouped by stored category, then by name; `Other` is last**:
  - *What*: `skill_group` uses the stored `source_category` first (when it maps to a non-Other group), then the category hints, then a fallback name map (SQL family, testing, backend, frontend, cloud, Tableau/Excel/Power BI as `Data & BI`), and only then `Other`. Each normalised skill name prints once, keeping the first spelling.
  - *Why*: Skills lines were scrambled (F24), and SQL tools and others landed in `Other` even when the stored category was known.
  - *Verified*: `test_resume_skill_groups.py` (grouping, `Other` last, one print per name, unmapped-category fallback, D3 fallback keys); `test_tailoring_evidence.py` skill-group pins unchanged.
- **Certifications print their stored description**:
  - *What*: a certification renders as `Name — Issuer, Date: description`. Absent parts are omitted with no trailing colon or comma, and newlines in the description are collapsed to spaces.
  - *Why*: Descriptions were stored but never rendered (F26).
  - *Verified*: `test_resume_sections.py` (with and without description, newline collapse).
- **Spoken languages get their own `## Languages` section after Education**:
  - *What*: the section is joined with ` · ` and omitted when there are no spoken languages. Education no longer carries a `Languages:` line. The programming-language Skills group keeps its name.
  - *Why*: The languages text was corrupted and sat inside the Education block (F27).
  - *Verified*: `test_resume_sections.py`; `test_pdf_languages_section.py` (the PDF writer renders the section); the `test_tailoring_evidence.py` assertion at line 236 changed to the new form (owner-approved).
- **Co-op and internship status bullets are dropped; the employment type appears once in the title**:
  - *What*: a highlight that only states a co-op or internship term or a program enrolment is excluded from writer facts and from rendered bullets. A position whose `employment_type` is co-op or internship shows `(Co-op)` or `(Internship)` once after the title, and a title that already says so is not tagged again. Achievements that merely mention co-op stay.
  - *Why*: Extraction moves prose employment types into highlights, so a status line was rendered as an achievement (F30).
  - *Verified*: `test_resume_status_bullets.py` (fact and render exclusion, title tagging, no re-tag, achievement kept).
- **Locations print `City, Region` or `City, Country`**:
  - *What*: the header and positions use `format_place`. A stored region is printed, otherwise the country as stored. `Remote` is unchanged. The stored city stays plain; the header region and country are carried separately.
  - *Why*: Locations were truncated, and region-less positions lost their country (F32).
  - *Verified*: `test_resume_locations.py`; `test_tailoring_evidence.py:230` changed from `Toronto | 555-0100` to `Toronto, ON | 555-0100` (owner decision 2026-12-13).
- **Renderer version is part of the tailoring cache key**:
  - *What*: `RESUME_RENDERER_VERSION = "resume-render-v2"` lives in `tailoring/domain/documents.py` and is concatenated into the digest payload prefix in `tailoring/application/service.py`. `_DIGEST_VERSION` and `TAILORING_VERSION` (`tailoring-draft-v3`) are unchanged, so no prompt version changes.
  - *Why*: A renderer-only fix shipped stale cached résumés (F45). Changing the constant now invalidates cached pairs and regenerates them with the normal single writer call.
  - *Verified*: `test_renderer_version_digest.py` (a bump makes one writer call and a new digest; an unchanged version reuses the pair with zero calls).

### Added
- **Benchmark `render_structure` metric for 03-tailor**:
  - *What*: five synthetic held-out cases (categorised and uncategorised skills, a certification with a description, spoken languages, a co-op status highlight, a region-less location). The new `render_structure` metric is part of the 03-tailor pass rule.
  - *Why*: The render changes need a measurable gate that the existing accuracy metrics do not cover.
  - *Verified*: `tests/benchmarks/test_tailor_render_structure.py`; `bench all --update-docs`: 03-tailor `render_structure` 1.0, calls/item 1.0, `unsupported_claim_rate` 0.0, all seven suites PASS.

### Not changed
- F28 (fill to one page, `MAX_*` caps) and F34 (link prefix, headline) stay open and are deferred to a follow-up ticket.
- The PDF writer layout is unchanged. The generic `##` parsing already renders the new section.

---

## [Unreleased] — 2026-12-12

### Changed
- **`bench --update-docs` works off a ticket branch**:
  - *What*: Without `--ticket` on a branch that is not `stage-*` (for example `main`), `--update-docs` now refreshes `benchmarks/README.md`, `metrics_latest.csv` and the charts and appends no `history.csv` row, instead of exiting with an error. An explicit but invalid `--ticket` is still rejected before any suite runs. The benchmark results test passes an explicit ticket so it no longer depends on the checked-out branch.
  - *Why*: `main` turned red after the Stage 24 merge because the test ran on `main`, and running the benchmarks with docs on `main` was impossible; history rows still belong to a ticket.
  - *Verification*: test-first (`test_history_non_stage_branch_updates_docs_without_history` red with exit 2, then green); full suite with the branch simulated as `main`; ruff and mypy over `src tests`.

---

## Stage 24 — Docs in the repository and benchmark history

### Added
- **Project docs live in the repository; benchmark runs keep a history**:
  - *What*: The `docs/` folder holds the product, architecture, workflow, decisions, persistence, security, testing, API events, known-issues, runbook and prompt-registry documents. A test checks that every prompt version constant in the code matches its entry in `docs/prompts.md`. `benchmarks/history.csv` is append-only: each `bench` run with `--update-docs` adds one row per suite (date, ticket, commit, prompt versions, accuracy, calls per item, deterministic share, p50 latency, pass flag). `bench` accepts several suite names, `all`, or `charts`, and takes `--ticket` to label the rows. `benchmarks/metrics_latest.csv` keeps the latest row per suite.
  - *Why*: Product and architecture knowledge was kept outside the repository, so it could drift from the code. Benchmark results were overwritten on each run, so quality could not be compared over time.
  - *Verified*: New tests cover the prompt registry, history append (byte-prefix preserved, header written once, foreign header refused), ticket resolution and rejection, and the seeded baseline rows. The full test suite passes, and the seven benchmark suites pass their gates.

### Changed
- **`bench charts` rebuilds the README and CSV from results**:
  - *What*: `bench charts` now also rewrites `benchmarks/README.md` and `benchmarks/metrics_latest.csv` from each suite's `benchmarks/<suite>/results.json` before drawing the charts. It runs no suite and appends no row to `benchmarks/history.csv`.
  - *Why*: Owner-approved fix (F1). Charts and the README could previously drift apart after a single-suite run, and a single-suite run now keeps the other suites' rows.
  - *Verified*: `test_single_suite_run_keeps_all_seven_readme_rows` covers a one-suite `--update-docs` run and `bench charts`, both keeping all seven README rows.

---

## Stage 23a — Architecture layout

### Changed
- **Source, tests and benchmarks follow the hexagonal layout; one entry point; per-suite benchmark charts**:
  - *What*: Each bounded context (`candidate`, `jobs`, `skills`, `tailoring`, `forms`, `resolve`) is split into `domain/` (pure), `application/` (use cases) and `ports.py` (Protocols); adapters live in `infrastructure/<technology>/`; the package root holds only `__init__.py` and `__main__.py`. `intake_cli.py`, `job_search_cli.py` and `bench.py` are merged into one entry point `entrypoints/app.py` (with `bootstrap.py` and `config.py`); benchmarks run as `python -m job_automation bench ...`. `tests/` mirrors `src/` with behaviour-based file and test names; shared fakes live in `tests/support/`. Every benchmark suite writes `benchmarks/<suite>/results.json`, and one chart module renders `benchmarks/charts/<suite>.svg` plus `overview.svg` (also standalone: `bench charts`). The 07-run suite now drives the real `run_pipeline` through a shared form stage (`jobs/application/form_stage.py`) and shared document step (`tailoring/application/files.py`); the hidden legacy `run --apply` path and its code are removed, and 07-run cases move to `07-run-v2` with reason-aware labels.
  - *Why*: The code did not match its own architecture rules (domain types depended on application code, three separate CLIs, test files named after review rounds), and the 07-run benchmark measured a legacy path instead of the run people actually use. A layout enforced by tests keeps every following change in the right place, and readable charts show benchmark results without reading raw numbers.
  - *Verification*: Test-first for every behaviour change; new architecture rules in `tests/architecture/test_import_boundaries.py` (domain purity, domain imports no ports, infrastructure imports no application, every context has `domain/` and `ports.py`, only the entry point imports `entrypoints`, no cross-module private imports). Full suite 862 passed (845 before; tests whose only subject was removed code deleted), ruff and mypy (115 files) clean, `bench all --update-docs` 7/7 PASS. 07-run held-out: route accuracy 1.0 → 1.0, calls/item 2.82 → 2.36, deterministic share 0.09 → 0.18. Dead code with no product caller is removed: the unused job-title expansion path (`jobs-expand-titles-v1` prompt, adapter, ports and wiring), the `should_end` stop hook, and unused candidate, storage, skill-catalog and trace helpers; skill-catalog cycle, duplicate and self-loop checks are now tested through the real `enrich` path. `httpx`, imported by the product, is now a declared dependency instead of arriving transitively. `form_stage` depends on narrow `DeliveryPort`/`FormFillPort` ports; `mypy src tests` is clean. Known gap: parked-posting resolution (`ResolveService`) is no longer reachable from `run`; it is planned for the run graph work.

## Stage 22 — Patchright browser layer

### Changed
- **Patchright replaces Playwright for the browser layer (stage 22, S1–S8)**:
  - *What*: The `playwright` dependency is replaced by `patchright>=1.50,<2.0` in `[project].dependencies`, the `browser` and `dev` extras (`pyproject.toml`, `uv.lock`). `infrastructure/browser/playwright_page.py` is renamed to `chrome_page.py` (`PlaywrightPage` to `ChromePage`, `PlaywrightJDPage` to `ChromeJDPage`; `bootstrap.py` wires `ChromeJDPage()`). Imports use neutral aliases (`BrowserError`, `BrowserTimeoutError`, `start_runtime`) from `patchright.async_api`, including the lazy imports in `jd_page.py` and `job_search_cli.py`. The browser runs the installed Chrome channel (`channel="chrome"`) with a persistent profile and `no_viewport=True`, without custom `user_agent`, `extra_http_headers` or `args`. The owner chose installed Chrome on 2026-12-12. Error codes are unchanged (`browser:launch_failed`, `form:browser:<ExcType>`, `snapshot:unreachable`).
  - *Form-stage fixes*: a field whose value no longer matches is refilled after a late mount and skipped when it already matches; snapshot retries after a navigation redirect and ends in `snapshot:unreachable` once retries are exhausted (non-transient errors are not retried); browser error detail is sanitized (first line only, capped at 160 chars, URL query, fragment and userinfo dropped, malformed URLs fall back safely).
  - *Import guard*: `tests/test_import_boundaries.py` fails if `src/` imports `playwright`, and the scan is covered by its own detection test.
  - *Why*: With Playwright, application sites kept blocking the CAPTCHA step: the challenge failed every time, even when a real person took over the visible window to solve it by hand, because the site still detected the automated browser. Patchright drives the same installed Chrome without those automation markers, so a person can complete the CAPTCHA again. Owner decision (2026-12-12). Domain code and ports keep their signatures.
  - *Verification*: PR-04 and PR-06 tests were written test-first; the working-tree and fix-back tests (`tests/test_run_form_stage.py`, `tests/test_import_boundaries.py`, `tests/test_audit_hardening.py`) were retro-checked by mutation; full suite 845 passed, 0 failed; `compileall` clean; ruff check and mypy (137 files) clean; `uv lock --check` ok; `grep -ci playwright pyproject.toml uv.lock` = 0. `bench all --update-docs` 7/7 PASS. 04-forms accuracy 1.0 and 07-run accuracy 1.0 with calls/item unchanged (0.1053 and 2.8182); only p50 timings moved. Not covered offline: the live operator check (`run --title "Junior AI Developer" --location "Toronto, ON, CA"`), which the owner runs.

## Stage 21 — Batch ranking and pipeline cleanup

### Added
- **Batch ranking, single-run tailoring, one-page résumé and pipeline cleanup (stage 21, BP-01..BP-04)**:
  - *What*: Each JobSpy page is scored in full before any tailoring, then postings are tailored in highest-coverage order (ties keep batch order) with the run stopping at the first tailored posting; the rest of the page is reported as `outranked` and offered again on a later run. Résumé PDFs that overflow one page trim the lowest-priority bullets (projects, then the oldest position (4th or later)) until they fit. The job search runs one lookup pass, indeed only, with no LinkedIn or title expansion. Review lists document flags before the approve prompt.
  - *Why*: The best matching posting gets tailored first, extra lookups and expansion passes are gone, and tailored résumés stay on one page without manual edits.
  - *Verification*: Test-first (`tests/test_run_pipeline.py`, `tests/test_pdf_writer.py`, `tests/test_review_warnings.py`, `tests/test_job_search_workflow.py`); full suite 804 passed, ruff and mypy clean, `bench all --update-docs` 7/7 PASS. New bench cases: 11-pipeline `batch_ranking` (tailored index 2, 4 calls) and 07-run `pdf_auto_fit` (one page, no model calls). Not covered offline: the live `run --no-form` operator check.

## Stage 20 — Tailoring writer v3

### Added
- **Tailoring writer v3: fact-linked bullets, facts-only checker and deterministic letter drop (stage 20, S1–S10)**:
  - *What*: Each résumé bullet must cite a valid fact id (`F1..Fn`) or fall back to the top fact of its position; unknown ids are dropped. A facts-only checker flags claims that are not in the profile or the stored facts (posting-only tools and numbers, status mismatches such as "completed" for an expected credential, and letter shape problems). Flagged letter sentences are dropped deterministically and the letter is re-checked. Credential status and a dated context block are passed to the writer; grounding stays in the service. The writer's user content is capped at 4,500 chars (posting brief cap lowered to 1,600) and over-size input fails closed without truncation. The service re-grounds bullets and the letter after each revision. The 03-tailor bench gains tuning and held-out fixtures in the v3 shape plus four adversarial cases (posting-only tech, unknown fact id, completed-expected credential, invented letter number).
  - *Why*: The letter and bullets should claim nothing beyond the profile, an expected credential should never read as completed, and an unknown fact reference should never reach the résumé.
  - *Verification*: Test-first (`tests/test_tailoring_grounding.py`, `tests/test_tailoring_v3.py`, `tests/test_tailoring.py`, `tests/test_benchmark_charts.py` v3 row re-pin); full suite 833 passed, ruff and mypy clean, compileall clean, `bench all --update-docs` 7/7 PASS (03-tailor `tailoring-draft-v3`: accuracy 1.0, calls/item 1.0, determinism 1.0 on both splits; zero unsupported claims after drop on held-out). Not covered offline: the `--live` 03-tailor run (reported, not gated) and the live `job_search_cli tailor --max-postings 1` operator check, which remain pending for the owner.

## Stage 19 — Tailoring evidence and résumé render

### Added
- **Tailoring evidence and résumé render (stage 19)**:
  - *What*: Evidence ranking picks posting-relevant skills (fixed groups), dated positions, header links, top 3 certifications, project taglines and coursework; the writer now receives a capped posting brief and ranked `F1..Fn` facts instead of the raw description. Certification dates count as allowed text for the number check. 03-tailor gains three messy-profile cases (JVM+security, Azure+React, Python+agents) with deterministic render checks.
  - *Why*: Fewer prompt tokens, résumés with real dates and links, no noise skills for unrelated postings.
  - *Verification*: Test-first (`tests/test_tailoring_evidence.py`); full suite 782 passed, ruff clean, `bench all --update-docs` 7/7 PASS, 03-tailor 100%. Not covered offline: the live `tailor --max-postings 1` operator check.

## Stage 18 — Slim job extraction

### Added
- **Slim job extraction v6 (stage 18)**:
  - *What*: `job-model-extract-v6` asks the model only for skills, years and facts; title, company, about-company and requirements are filled from posting facts and JD lines. Headingless JDs keep their requirement/years signal lines past the unlabeled cap. A deterministic pre-screen skips explicit clearance cues and postings whose required section is below 60% owned (best case) before any model call, and a JD-hash cache (`job_model_cache`, migration 0005) skips repeat extraction. New benchmark case: a 2,400+ char headingless JD (16-extraction) and a preferred-heavy JD kept (11-pipeline).
  - *Why*: Fewer prompt and output tokens per posting, zero model calls for hopeless or repeated postings, no lost requirement lines on headingless JDs.
  - *Verification*: Test-first (`tests/test_extraction_quality.py`, `test_job_model_extractor.py`, `test_job_prescreen.py`, `test_job_model_cache.py`); full suite 759 passed, mypy clean, `bench all --update-docs` 7/7 PASS (02-match 0.8132 unchanged, 11-pipeline Det. Share 0.40); the 11-pipeline bench now covers a clearance-skip case and a cache-hit re-run case (0 calls). Not covered offline: the live Ollama token check.

## Stage 7 — Bounded pipeline, tracing and analytics

### Added
- **Pandas-backed benchmark analytics & SVG charts (`src/job_automation/benchmarks/charts.py`)**:
  - *What*: Added `build_metrics_frame` and `render_benchmark_charts` powered by `pandas.DataFrame`, exporting `benchmarks/metrics_latest.csv` and two vector SVG charts (`benchmarks/charts/benchmark_accuracy_and_determinism.svg`, `benchmarks/charts/llm_calls_and_latency.svg`) automatically during `python -m job_automation.bench all --update-docs`.
  - *Why*: Makes per-stage accuracy, deterministic share, LLM call budgets, and offline p50 latency immediately readable for reviewers and engineers without requiring external plotting servers or manual chart edits.
  - *Verification*: Written test-first in `tests/test_benchmark_charts.py` (5 tests covering DataFrame validation, NaN handling, CSV round-trip, valid XML/SVG output, and XML escaping).

- **Single-file interactive terminal app & 1-step CLI (`src/job_automation/app.py`)**:
  - *What*: Unified entry point (`python -m job_automation`) launching an interactive terminal menu (résumé load, profile view/edit, job search & tailoring, benchmark runner, trace viewer, DB reset) plus direct 1-step CLI commands (`load`, `run`, `traces`, `bench`, `reset`).
  - *Why*: Replaced a multi-step manual workflow (`ingest` -> `profile` -> `gaps` -> `status` -> `confirm --expected-revision N` -> `run`) that blocked everyday local use and quick testing.
  - *Verification*: Covered by `tests/test_app_and_tracing.py`.

- **Owner-only JSONL LLM tracing (`src/job_automation/infrastructure/trace_sink.py`)**:
  - *What*: Wired `JsonlTraceSink` and `TracingLLMPort` in `bootstrap.py` across all model roles (`MODEL_EXTRACT`, `MODEL_WRITER`, `MODEL_FORM`), writing `0o600` metadata-only traces to `<app_data_root>/traces/YYYY-MM-DD.jsonl` (toggleable via `JOB_AGENT_TRACE`).
  - *Why*: Provides full observability into model tags, prompt versions, token counts, latency, and error codes while never logging hard PII or credentials.
  - *Verification*: Covered by `tests/test_app_and_tracing.py`.

## Earlier changes without a stage tag

### Changed
- **Benchmarks package reorganization (`src/job_automation/benchmarks/`)**:
  - *What*: Moved 7 root-level `*_benchmark.py` modules into `src/job_automation/benchmarks/` (`facts.py`, `match.py`, `tailor.py`, `forms.py`, `resolve.py`, `run.py`, `pipeline.py`) and updated `bench.py` to auto-refresh `benchmarks/README.md` with deduplicated prompt revision history.
  - *Why*: Keeps the top-level package clean and separates evaluation harnesses cleanly from production domain and infrastructure modules.

- **Direct résumé readiness (`src/job_automation/bootstrap.py`, `src/job_automation/intake_cli.py`)**:
  - *What*: The mandatory intake gate was dropped from `bootstrap.py` and `intake_cli.py`, and `--expected-revision` became optional on `ingest`/`confirm`. Correction (2026-12-12): the gate still applies to tailoring. `select_evidence` raises `tailoring:candidate_not_ready` when `intake_status` is not `ready`.
  - *Why*: A loaded résumé can start job search without repetitive manual confirmation loops.

### Fixed
- **Engineering audit & static gate hardening**:
  - Replaced hardcoded `asyncio.sleep(0.5)` in `PlaywrightPage._settle()` with explicit `wait_for_load_state("domcontentloaded", timeout=5_000)`.
  - Fixed `ArtifactStore._directory()` to open `self._root` directly with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW` and `(st_dev, st_ino)` checks, fixing 38 sandboxed `PathTraversalError` failures while preserving symlink/TOCTOU protection.
  - Guarded global `rl_config.canvas_basefontname` in `pdf_writer.py` with `_FONT_LOCK = threading.Lock()`.
  - Made `bootstrap._write_private()` atomic (`mkstemp` + `fchmod(0o600)` + `fsync` + `os.replace`, refusing symlinks).
  - Removed unused `langchain` dependency from `pyproject.toml` and duplicate `_NoSearchPort` class in `job_search_cli.py`.
  - Resolved `ruff` and strict `mypy` issues across `src/` and `tests/`.
