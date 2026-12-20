# Changelog

A concise, human-readable record of notable changes to `job_automation`—explaining **what** changed and **why** it mattered.

---

## Unreleased

- **Indeed search removed:** Greenhouse is now the only search source. The JobSpy/Indeed adapter, its subprocess isolation and the `python-jobspy` dependency are gone (with `beautifulsoup4`, `curl-cffi`, `markdownify` and `soupsieve`; about 870 lines of `src`). Resuming a run started by the Indeed search stops with `run:indeed_removed` (exit 2), and the legacy `search` / `resume-search` commands stop with `search:indeed_removed` (exit 2). The paging settings are renamed: set `JOB_AGENT_SEARCH_MAX_REQUESTS` and `JOB_AGENT_SEARCH_BACKOFF_SECONDS` instead of `JOB_AGENT_JOBSPY_MAX_REQUESTS` and `JOB_AGENT_JOBSPY_BACKOFF_SECONDS`, whose values are no longer read. Greenhouse runs behave as before.
  - *Why:* v1 searches Greenhouse only; a second search path doubled the code to review and kept a scraping dependency in the repository.

- **Board catalog:** `run` without `--greenhouse-board` now searches a shipped catalog of 294 public Greenhouse boards instead of Indeed. Boards are listed without job descriptions (bounded concurrency, at most 3 tries on HTTP 429/5xx), and a description is downloaded only when a posting reaches the job-description step; a failed download parks that posting as `jd_unavailable` for the next run. The run diary shows boards listed, boards failed and descriptions fetched. `--greenhouse-board` and `JOB_AGENT_GREENHOUSE_BOARDS` are now debug overrides; `JOB_AGENT_GREENHOUSE_CONCURRENCY` is new. NVIDIA Build is now the code's default provider.
  - *Why:* five typed boards found too few postings, and downloading every description up front cost time on postings the filters drop anyway.

- Documentation now describes v1 as it will ship: NVIDIA Build is the only v1 provider (Ollama and Groq are paused, their code kept), and v1 is one command that works through every matching Greenhouse posting and stops only for missing answers and the human Submit click. The README lists the v1 roadmap, the decisions deferred and the approaches moved away from; known issues name the ticket that fixes each one, and paused-provider issues moved to a deferred section. `.env.example` sets `LLM_PROVIDER=nvidia`. No code changed.

- Live results for bounded runs on 2026-12-19: a form dropdown or type-ahead that cannot be filled (`form:option_not_found`), a field the page cannot locate (`form:field_missing`) and a writing step that fails twice (`tailor:schema_invalid`) each park only their posting, and the run exits normally. The tailoring draft is retried exactly once. The Location (City) type-ahead itself still does not fill and is tracked as a known issue.

- Live check of park-and-continue: a bounded `run --max-postings 3` with the model timeout forced to one second parked all three postings as `extract:timeout` and exited normally, where the same run before the change stopped with an error after the first posting. `docs/runbook.md` now describes how to repeat this check.

- A bounded `run --max-postings N` no longer ends on the first bad posting. A model timeout or schema failure while scoring or writing one posting, a PDF the charset cannot render, or a form dropdown option or field that cannot be found now parks only that posting, with a reason such as `tailor:schema_invalid` or `form:option_not_found`, and the run goes on to the next one and exits normally; the report lists each parked posting. A cover-letter or résumé draft that fails validation is retried once before parking, and typographic characters outside the PDF charset (non-breaking hyphens, arrows, `≥`, odd spaces) are replaced by plain equivalents instead of failing the PDF. `load` retries a failed experience section once at half the output cap before falling back to role review, so a four-section résumé may use five model calls.

- Every `load` and `run` now appends an anonymized entry to a monthly run diary (`docs/run-diary/YYYY-MM.md` in the source checkout, else `<app_data_root>/run-diary/`): what was run, what was expected and what actually happened, plus one issue entry per failure or park with its step, code, exception class, source file and line, and a fingerprint that repeats when the same bug recurs. A form failure now names the field (id, label, type, option count), and an LLM schema failure names the résumé section and token count, so a live failure can be triaged from the file alone. Postings appear only as board slug plus hash; no company, job title, URL, personal value, prompt, response or exception message is written. The diary follows the trace switch, and a failed diary write never changes a run's outcome or exit status. No model calls were added. Known defects are now listed publicly in `docs/known-issues.md`, with did, expected, actual and fix columns.

- `load` records the résumé address's home country as authorized to work with no sponsorship required, so Greenhouse forms answer the required authorization and sponsorship questions instead of parking, and matching no longer rejects home-country postings. Nothing is inferred for other countries or for a résumé without a recognizable country, and an answer entered in `profile` always wins and survives later `load` calls.

- `run --max-postings N` now also works with a Greenhouse form run that stops before Submit (`--form-site greenhouse --no-submit`): each processed posting fills its form and ends `cancelled` with `NO_SUBMIT`, still without application history or a resumable checkpoint. The form stage may use up to ten model calls per posting, tool calls included, each recorded in the private trace; documents keep the four-request limit. A bounded form run that could reach Submit, or one with `--resume`, is still refused. Each posting's browser window closes when the next posting opens.

- Form filling: the model now fills only empty required non-legal fields; optional fields are filled from the profile or left empty. Name fields come from the profile only, name-pronunciation fields stay empty, and the form never types a link, email or handle that is not the candidate's own. A model's request to park is accepted only after the page is rechecked.

- Greenhouse fixes: a picked phone-country dropdown that shows only its dial code (such as `+1`) counts as selected and reads back correctly; résumé and cover-letter upload fields are found by their group name; an invisible reCAPTCHA badge no longer pauses the run for a CAPTCHA.

- Cover letters may be 170–400 words (four paragraphs of about 70–90 words), so a full four-paragraph letter is no longer parked as too long. Team and function names in a posting ("partner with Security, IT, and Engineering") are no longer read as unsupported employers. Earlier cached drafts are regenerated once.

- `run --no-form --max-postings N` (N = 1–3, one `--greenhouse-board`) is a bounded document run: it scores only the first N distinct postings from that board and writes PDFs and the report to a fresh per-run folder, without application history, a form or a resumable checkpoint. On `--provider nvidia` each posting may use at most four model requests, and each request is recorded in the private trace before it is sent; a fifth is refused.

- Writer emphasis such as `**APIs**` is removed before the factual check and rendering, so résumé PDFs show no literal stars and emphasis cannot hide an unsupported claim; unbalanced markup fails instead of being guessed. An empty project stack no longer leaves a dangling `·`. Earlier cached drafts are regenerated once.

- Bounded document runs omit raw completion files and retain a disposition for every admitted posting, including those not processed after an error.

- NVIDIA writing requests a JSON object directly and validates it locally. On a schema failure the trace includes the reported completion count when available, without saving the response text.

- Cover-letter revisions request only the letter, not a second résumé. A failed structured response records a reason such as output truncation or invalid JSON without logging generated text. The document gate and call limit are unchanged.

- Ollama, NVIDIA (via LangChain `ChatNVIDIA`) and Groq all stay selectable; `load` quality is compared across them. The fixed catalog probe is synthetic only. On a full multi-page résumé, `load` passes on NVIDIA; Groq and Ollama have known limits (see the [runbook](docs/runbook.md)).
- `load` extracts each résumé entry once: leadership and community entries are stored as projects, and duplicate and split rows merge, still within four model calls including retries. The Ollama runnable cache is keyed by schema class, so two schemas with one class name never share a runnable.

- `start` accepts one résumé path and combines intake, public Greenhouse search, ranking, PDF generation and form preparation without a second command.
- `load` uses section-aware extraction for documents with recognized experience and project sections. The four-call limit includes retries.
- `run --greenhouse-board TOKEN` selects public Greenhouse job listings and prepares at most one eligible posting. The form-site option remains a destination filter.
- PDF résumés whose bullets use the WinAnsi `0x7f` glyph keep their bullets and wrapped bullet lines instead of leaking the control glyph.
- Terminal runs stop before final submission and leave the filled form available for manual review. Use `--no-form` for document-only checks. See the [runbook](docs/runbook.md#form-check-stop-before-submission) for what a form check does and does not cover.

---

## 2026-12-16 — Retire offline replay reports

- Removed the seven replay suites, reporting command, generated charts and duplicate mock-heavy checks. Kept focused contract tests and moved the live verification plan to the testing guide (since folded into the [runbook](docs/runbook.md)).
- Updated the [runbook](docs/runbook.md) to distinguish a document-only run from filling an application without submitting. Older entries refer to the behavior and commands available at the time.

---

## 2026-12-16 — Test maintenance

- Reused one offline forms benchmark run for related Greenhouse and metric checks, retaining their assertions.

---

## 2026-12-15 — Run Accounting and Form Progress

- Runs continue across search pages until the posting quota, request budget, end of results, or a search error stops them. Reports count duplicate occurrences and final parked postings, and include reasons and details for parked forms and matching skips.
- Common cookie banners get a deterministic dismissal attempt. Bare “Save” is no longer treated as navigation, and two unchanged form steps park with an explicit reason. Form traces contain timestamps and structural counts without page text or field values.
- Offline cases cover pagination, report reconciliation, cookie handling, stuck forms, and trace privacy; no model calls were added.

---

## 2026-12-15 — Tailored Résumé Dates, Brief Budget, Cover-Letter Length & PDF Layout

- **Year-only dates stay as written (`tailoring/domain/documents.py`, `pdf_writer.py`):** A date such as `2025` or `2021 – 2022` now prints as entered, with no invented `Jan` prefix. `2025-03` still prints as `Mar 2025`.
  - *Why:* Tailored résumés were claiming a month the candidate never gave.
- **Richer writer brief with fixed position labels:** The brief budget rose from 3,600 to 9,000 characters. Each role keeps at least its top two facts, and roles are labelled `P1`..`Pn`. If the model returns a role as "Title at Company" or by fact id, the role is still matched, so bullets are no longer dropped to a single verbatim line.
  - *Why:* Multi-role profiles were losing most of their facts and falling back to one bullet per role.
- **`facts_dropped` is now recorded:** The number of facts left out of the brief is kept on the tailoring result and in `report.json`, instead of `null`.
- **Cover letters of 170–320 words pass:** A concise letter of about 200 words is no longer parked for being too short. A revision request now states the exact word count and how many words to add or remove.
  - *Why:* A clean 200-word letter was being parked for missing a 230-word floor.
- **Commute and date claims are checked:** A letter that says it can work hybrid or onsite is blocked unless the posting says so. "This June" written in December is flagged, and "completed in June 2026" passes. Apologetic openings such as "Although my formal education..." are flagged.
  - *Why:* The letter was inventing commute openness and using dates relative to the wrong month.
- **Cleaner résumé PDF:** Duplicate skill names such as `Azure` and `Microsoft Azure` appear once, stray `**` marks are gone from project titles, a wrapped contact line no longer ends in a loose `·`, Education uses a styled layout with right-aligned italic dates, and certifications are printed.
- **Offline benchmark (`03-tailor`):** New synthetic cases cover each fix above and the render-structure check now looks for the same defects.
- **Version bumps:** The tailoring and renderer versions were raised so cached drafts are rebuilt under the new rules. Older drafts remain readable.

---

## 2026-12-15 — Résumé Intake Truthfulness, PDF Skill Parsing & Compact Extraction Schema

- **Planned and study skills kept out of confirmed skills (`candidate/domain/extraction.py`, `infrastructure/llm/resume_parser.py`):** Skills under lines marked *planned*, *not yet verified*, or *current study* are excluded deterministically after extraction, while skills verified elsewhere on the résumé (for example `Python`) and skills on prototype projects are kept. Re-loading a master CV also purges previously stored planned skills.
  - *Why:* A 9B model kept promoting unverified portfolio items such as RAG into the confirmed skill list, which then reached matching and tailored résumés. Prompt rules alone were not reliable enough, so the check is now in Python.
- **PDF glyph cleanup and skill categories (`infrastructure/documents/decoder.py`, `candidate/domain/skill_names.py`, `candidate/domain/extraction.py`):** Stray PDF bullet characters are removed, bold category labels are kept across wrapped lines, and phrases such as `Entity Framework Core` and `Unit/Integration Testing` stay whole.
  - *Why:* Bullet glyphs leaked into category names and wrapped skills were split into word fragments, which cluttered the stored skill list.
- **Header contact lines and location (`candidate/domain/privacy.py`):** Contact lines separated by middle dots or bullets are split, so `Toronto, ON, Canada` on the top line fills city, region, and country on load. Role locations in the work history are still left unredacted.
  - *Why:* Many résumés put the address on the same line as the phone and email, with no "Address:" heading, so the profile was left blank.
- **Project stacks, credentials, status caveats, and leadership (`candidate/domain/extraction.py`, `privacy.py`):** `Technologies:` lines fill `projects[*].tech_stack` (dates and repository links are ignored), degree credentials, role locations, and certification issuers are populated when present, `Status:` caveats are kept on roles and projects, and the Technical Leadership & Community Involvement section and CPD entries are retained.
  - *Why:* These fields were dropped or misfiled, which weakened both the profile and the tailored résumé.
- **Compact extraction schema, version `resume-extraction-v12` (`infrastructure/llm/resume_parser.py`, `resume_few_shot.json`):** Optional fields are no longer marked as required in the JSON schema, and skills are no longer repeated in the top-level list. Older payloads that spell out every null still validate.
  - *Why:* The previous schema inflated the output with empty fields and duplicated skills, which slowed extraction. The synthetic master-CV benchmark now shows at least a 25% reduction in output tokens.
- **Offline extraction benchmark gates (`benchmarks/extraction_corpus.py`, `benchmarks/extraction_stage.py`):** Synthetic master-CV cases check for zero planned-skill leaks, full parsing accuracy, and the token reduction target, all offline.
  - *Why:* The extraction benchmark previously only checked section and bullet recall, so these regressions could pass unnoticed.

---

## 2026-12-15 — Live Prompt Sweep & Benchmark Trends Chart

- **Benchmark trends chart (`benchmarks/charts.py`, `benchmarks/runner.py`):** Added `benchmarks/charts/trends.svg`, plotting accuracy, calls/item, and determinism share across the last 30 revisions from `benchmarks/history.csv` (refreshed by `bench all --update-docs` and `bench charts`; fails closed on a foreign history header).
- **Live prompt sweep (`bench all --live [--save-dir DIR]`):** Runs `16-extraction`, `02-match`, `03-tailor`, and `04-forms` in order against local Ollama through `SerializedLLMPort`, writing per-suite JSON and `live-sweep.md` (with offline baseline deltas and token totals) to a folder outside Git, with `preflight_live_bench` checking extract, writer, and form model settings up front.

---

## 2026-12-15 — ATS Classification, Year-Only Experience Calibration & JD Extraction Hardening

- **Greenhouse short-links & live ATS host classification (`jobs/domain/sites.py`):** Mapped `grnh.se` to `"greenhouse"` and eight live ATS domains (`icims.com`, `bamboohr.com`, `dayforcehcm.com`, `workable.com`, `sapsf.eu`, `oraclecloud.com`, `applytojobs.ca`, `recruiterbox.com`) to a new `"ats"` site kind excluded from `--form-site` filter choices.
  - *Why:* `--form-site greenhouse` previously filtered out valid `grnh.se` Greenhouse short-links as generic `external:` hosts, while known external ATS portals lacked clean classification without routing into unsupported form adapters.
- **Year-only experience midpoint & `hard_years` skip detail (`skills/domain/resolver.py`, `jobs/domain/{models,policies}.py`):** Replaced year-only employment spans in `total_experience_months` with midpoint-length month-exact substitutes (`(min_months + max_months) // 2`, preserving month-exact and unknown-endpoint spans and interval-union overlap merging), added a numbers-only `detail` on `hard_years` skips in `MatchResult`, and bumped `MATCHER_VERSION` to `matcher-v3`.
  - *Why:* Using `.min_months` collapsed multi-year year-only timelines (such as `2021–2022`, `2024–2025`, `2025–Present`) down to ~1.2 years and over-skipped qualified candidates with empty skip details; bumping `MATCHER_VERSION` automatically re-evaluates prior skips.
- **JD extraction post-verification & chunker hardening (`job-model-extract-v8`, `infrastructure/llm/job_inference.py`, `jobs/application/pipeline.py`, `shared/llm_trace.py`):** Excluded Workday/ATS metadata footers (`Job Family Group`, `Time Type`) from `requirements[]` in `chunk_jd`, added deterministic `verify_sponsorship` (`"not_offered"` kept only when an explicit denial pattern matches JD text, else `"unknown"`), added deterministic `verbatim_keyword_recall` (`CI/CD`, `RDBMS`, `Scrum`, `API development`, `event-driven`) at zero extra LLM calls, wired `inherit_country` fallback in `with_posting_facts` when JD prose leaves `countries` empty, added `footer_dropped` / `sponsorship_reset` / `keyword_recalled` trace metrics, and bumped `JOB_MODEL_VERSION` to `job-model-extract-v8`.
  - *Why:* Stopped unstated `sponsorship: "not_offered"` hallucinations, metadata-footer leakage, and missed explicit skills without increasing the 1-call-per-posting budget, while invalidating stale `v7` cached job models cleanly.
- **Offline tests & benchmarks (`02-match`, `16-extraction`):** Added regression cases for `grnh.se`, year-only midpoint matching, `hard_years` skip detail, metadata footers, verbatim skill recall, country fallback, and sponsorship verification (`1,590` tests passing, `7/7` benchmark suites PASS).

---

## 2026-12-15 — Intake Reliability & Failure Details

- **Résumé loads keep their full output room:** The token estimate now assumes 3.5 characters per token instead of 2, so a 16k-character master CV keeps the full 8,192-token output budget under the default context size.
  - *Why:* The old estimate cut the output room to about 5,300 tokens, which truncated longer résumés mid-JSON.
- **Failed model calls keep their real error code and token counts:** Specific codes (`output limit reached`, `token usage missing`, `invalid structure`) are no longer replaced by a generic schema code. Failed trace rows record Ollama token counts when Ollama reports them, and schema failures record which fields failed, never the values.
  - *Why:* Makes a failed intake call diagnosable from `traces` without exposing résumé content.
- **`load` prints one line on failure:** Domain and model errors print the error code and exit with status 1 instead of a stack trace.
- **Region is editable and city and region are listed as gaps:** `profile` asks for state or province, and `gaps` lists city and region as non-blocking when they are missing.
  - *Why:* Application forms ask for both, and they were not being filled from the profile.

---

## 2026-12-15 — Documentation Redesign & Code Hygiene

- **Redesigned `README.md` and `docs/` for human readers and contributors:** Rewrote all repository guides (`product`, `architecture`, `workflow`, `decisions`, `security`, `persistence`, `prompts`, `testing-benchmarks`, `runbook`, `project-status`, `known-issues`, `history`) in plain Senior-to-Junior onboarding style—explaining the *why* behind each component, adding concrete prompt examples to `docs/prompts.md`, keeping only unresolved issues in `docs/known-issues.md`, and moving offline verification commands into `README.md`.
- **Removed obsolete and process-only docs from the repo:** Dropped outdated API stubs, obsolete placeholders, and internal workflow-process notes so every file in `docs/` reflects live code.
- **Cleaned terminology and brittle doc assertions:** Replaced internal role labels in user-facing docs and docstrings with clear user/candidate wording, and updated doc-consistency tests to check active contracts rather than resolved historical tables.

---

## 2026-12-14 — Site Login, MCP Mail, Whole-Page Form Intelligence & Form Site Filtering

- **Multi-step auth, MCP/IMAP email codes & bounded form tool loop:** Added visible-only auth page classification (`email_first`, `sign_in`, `register`, `code_entry`, `secondary_mfa`, `sso_only`), `McpMailAdapter` (stdio/HTTP JSON-RPC 2.0) with IMAP fallback (`FallbackMailPort`), ephemeral `SecretVault` opaque handles (`cred_N`, `otp_N`), `FormOpenWriter` (`form-open-writer-v1`), and the bounded 11-tool `LangGraphFormToolLoop` (`orchestration/form_graph.py`, zero submit tools, no checkpointer).
  - *Why:* Real ATS portals split login across multiple steps and send email verification codes; keeping secrets behind opaque Python handles and skipping secondary MFA/SSO fail-closed lets the browser advance safely without leaking credentials or HTML to the model.
- **Form site labels, `--form-site` filter, `--no-submit` & matching calibration:** Added pure hostname-based ATS classification (`jobs/domain/sites.py`), opt-in `--form-site` / `RUN_FORM_SITES` filtering, `--no-submit` dry-run stops before `SubmitLedger.reserve`, preferred/range years calibration, and sentence-scoped `status_mismatch` checking.
  - *Why:* Lets users target specific ATS portals, dry-run live forms safely without clicking submit, and avoid false skips on preferred years or expected graduation dates.
- **Whole-page form answers (`form-answers-v3`) & deterministic profile resolver:** Batched all unresolved non-sensitive fields of a page into one context-capped call, added deterministic resolution for sponsorship, work authorization, location, previous employment, preferred name, and one-time pronoun prompts, and validated every select answer against live DOM options.
  - *Why:* Eliminated redundant per-field model calls, prevented non-option values from reaching the browser, and guaranteed zero model overrides on legal fields.
- **Stable form DOM IDs & custom dropdowns (`react-select`):** Switched `ChromePage` to unique per-document `data-ja-id` attributes, added `aria-labelledby` resolution, and probed custom comboboxes to click verified options by index.
  - *Why:* Prevented dynamic DOM insertions from colliding field IDs and unlocked Greenhouse-style `react-select` dropdowns.
- **Browser failure safety & hard-PII form guards:** Mapped all Patchright failures into value-free `PageError` codes (never leaking typed passwords), recorded mid-form browser errors as `failed` cleanly into `report.json`, added upfront `MODEL_FORM` preflight validation, and enforced `HardPiiBlocked` before any form LLM prompt is built.
  - *Why:* Live testing showed vendor errors could echo typed field values and missing `MODEL_FORM` only failed after search; failing fast and keeping errors code-only closes both gaps.

---

## 2026-12-13 — Grounded Tailoring v4, Group Matching, Document Gate & Expanded Skill Catalog

- **Document quality gate before the browser:** Added deterministic hard-flag checks (`letter_length`, `gap_admission`, `project_attribution`, `date_mismatch`, `unsupported_employer`, `status_mismatch`) with at most one automatic targeted revision; surviving hard flags park the posting before Chrome opens, while raw drafts are saved to `writer_raw.json`.
  - *Why:* Prevents unsupported claims or misattributed projects from ever reaching a live employer form.
- **Relevance-ranked writer brief (`tailoring-draft-v4`):** Passed posting requirements, duties, and non-skill asks into the brief, scored candidate facts by relevance while pinning key credentials/coursework, allowed catalog aliases/kin of cited tools, and checked grounding against the full confirmed profile.
  - *Why:* Earlier list-order trimming dropped strong facts and forced useful bullets out when a résumé used a tool alias.
- **Group-based matching & W3 ranking:** Switched `match_job` to count `any_of` requirement groups once, enforced strict overall minimum years with degree-or-years alternatives, removed the ambiguous `unchecked` bucket in favor of explicit `matched`/`missing`/`years`/`degree` fields in `match.json`, and adopted **W3** ranking (required group coverage → preferred coverage → met required groups → batch order).
  - *Why:* Flat skill percentages penalized candidates for missing unused alternatives in `"A or B"` groups, and W3 scored `1.0` vs `0.6` for 2:1 weighted scoring across benchmark splits.
- **Verbatim job extraction (`job-model-extract-v7`):** Kept verbatim requirement lines and responsibilities in Python, added `non_skill_requirements` with `any_of` alternatives, rejected generic skill phrases, and moved duty-only/preferred skills out of required skills.
  - *Why:* Preserved concrete job asks and stopped generic buzzwords from inflating missing-skill counts.
- **Skill catalog upgrades & résumé renderer polish (`resume-render-v3`):** Expanded the seed catalog in place via `ensure_seeded`, resolved aliases and `implies` relations during prescreen and matching, cleaned non-skill fragments on load, grouped rendered skills by category (`Other` last), added a dedicated `## Languages` section, rendered certification descriptions and project tech stacks, dropped co-op status bullets, and stamped `RESUME_RENDERER_VERSION` into the tailoring cache digest.
  - *Why:* Keeps stored skills accurate, ensures formatting fixes immediately invalidate stale cached résumés, and matches clean ATS résumé structure.

---

## 2026-12-12 — LangGraph Run Graph, Patchright Migration & Hexagonal Layout Enforcement

- **Full LangGraph `run` orchestration with durable `run --resume`:** Moved the entire `run` pipeline onto one LangGraph state graph (`orchestration/run_graph.py`) with pure Python edge routing (`run_edges.py`), native human interrupts (CAPTCHA, document review, final review, parked resolution), and a `SqliteSaver` checkpointer in private `run-state.db`. Added migration `0006` (`posting_outcomes` with version-stamped re-evaluation and `submit_attempts` idempotency ledger) and `RUN_MAX_POSTINGS` (default 3, capped at 5).
  - *Why:* A plain loop cannot pause cleanly across CAPTCHAs, reviews, or `Ctrl-C` restarts; durable checkpoints let users resume with zero repeated search, extraction, or tailoring calls while guaranteeing no double submits.
- **Replaced Playwright with Patchright on installed Chrome:** Swapped all browser adapters to Patchright driving the local Google Chrome channel with a persistent profile, and guarded against re-introducing Playwright in architecture tests.
  - *Why:* Standard Playwright automation markers caused sites to reject even manually solved CAPTCHAs; Patchright lets real humans complete verification in the visible window.
- **Strict hexagonal package layout & benchmark history:** Split every bounded context into `domain/`, `application/`, and `ports.py`, unified all CLIs into `entrypoints/app.py`, enforced import boundaries via `tests/architecture/test_import_boundaries.py`, added the AST-checked prompt registry (`docs/prompts.md`), and introduced append-only `benchmarks/history.csv` plus per-suite SVG charts (`bench charts`).
  - *Why:* Prevents domain/infrastructure coupling, removes duplicate CLI entry points, and preserves comparable benchmark history across changes.

---

## 2026-12-10 – 2026-12-11 — Bounded Pipeline, Terminal App, Grounded Writer & Tracing

- **Batch ranking & 1-page PDF auto-fit:** Scored each JobSpy page before tailoring top matches first, auto-fit overflowing résumé PDFs deterministically (scaling down to 9 pt then trimming lowest-priority bullets), and removed dead title-expansion code.
- **Fact-linked tailoring (`tailoring-draft-v3`) & slim extraction (`job-model-extract-v6`):** Required every résumé bullet to cite a numbered candidate fact (`F1..Fn`), added deterministic letter sentence dropping for unsupported claims, introduced a zero-token prescreen, and added `job_model_cache` (migration `0005`).
- **Unified terminal app, JSONL traces & `pandas` benchmark charts:** Added the interactive `python -m job_automation` menu and one-step commands (`load`, `run`, `traces`, `bench`, `reset`), user-only (`0600`) metadata JSONL LLM tracing (`trace_sink.py`), and `pandas`-built SVG charts for all 7 benchmark suites.

---

## 2026-12-06 – 2026-12-09 — Core Domain Foundations

- **Built the six core bounded contexts and adapters:** Delivered local PII-scrubbed résumé intake (`Candidate` v3 with optimistic locking and `v1 → v2 → v3` upgrades), the industry-neutral `SkillCatalog` DAG and pure experience resolver, process-isolated JobSpy discovery with `OD-25` deduplication, grounded PDF tailoring (`reportlab`), Keychain-backed form automation with mandatory human review (`SubmissionGate`), parked-posting resolution (`resolve/`), and symlink-safe atomic file storage (`0600`).
