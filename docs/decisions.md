# Engineering Decisions

When you join an existing codebase, the most useful thing a senior developer can share isn't *what* the code does (you can read the code)—it's **why** it was built this way and what alternatives we explicitly rejected.

This document summarizes the key active product and architectural decisions behind `job_automation`.

---

## 1. Local-First Terminal App, No Cloud or Web Shell

**Decision:** Keep `job_automation` as a single-user local Python 3.13 terminal application (`python -m job_automation`) using local Ollama models, native `sqlite3`, and local private files. A FastAPI web server and an Electron/React desktop UI are explicitly out of scope.

**Why:** A candidate's résumé, contact details, work authorization, and application history are highly sensitive personal data. Running locally keeps everything on the user's machine at zero API cost and lets us iterate on extraction, matching, tailoring, and browser automation without maintaining a web frontend or IPC bridge.

**Rejected alternatives:** Cloud LLM APIs (privacy risk + per-token cost); building a FastAPI + Electron desktop app before the core pipeline was rock-solid (high maintenance overhead for zero functional gain).

---

## 2. Hexagonal Architecture Without Frameworks

**Decision:** Organize the codebase into pure domain packages (`candidate`, `skills`, `jobs`, `tailoring`, `forms`, `resolve`), narrow `Protocol` ports, concrete adapters under `infrastructure/`, and one explicit composition root (`entrypoints/bootstrap.py`). No ORM, no DI framework, no generic `BaseRepository`.

**Why:** Keeping SQL, HTTP, Ollama, Patchright, and LangGraph completely out of `domain/` makes business rules trivial to unit-test and reason about. Explicit constructor injection in `bootstrap.py` lets you see the entire object graph in one file without hidden container magic.

**Rejected alternatives:** SQLAlchemy ORM (hides transaction boundaries and WAL/CAS semantics); global singletons or service locators (make offline testing and isolation fragile).

---

## 3. Deterministic Python Core + Bounded Hybrid Tool Loop for Auth & Forms

**Decision:** Deterministic Python owns search filtering, deduplication, matching, ranking, tailoring grounding, the document gate, the run graph, OS Keychain credentials, `SubmissionGate`, CAPTCHA pauses, hard PII, and legal/EEO fields. Bounded LangGraph tool calling (`form-tool-v1`, 11 allowlisted tools, capped at 8 LLM calls / 12 tool steps / 3 empty repeats) is permitted *only* inside Auth + Form handling.

**Why:** Early attempts at purely static form rules could not keep up with multi-step ATS login flows (`email → password → verification code`) and diverse open-ended screening questions. At the same time, giving an open-ended agent control over the entire pipeline breaks reproducibility and safety. Scoping tool calling strictly to Auth + Form—while keeping zero submit tools and enforcing legal/PII rules in Python—gives us the reliability of code where stakes are highest and the adaptability of a model where web layouts vary.

**Rejected alternatives:** Unbounded autonomous agent loops across the whole pipeline (unpredictable, high token cost, unsafe); rigid regex-only form handling (parks too many fillable applications).

---

## 4. LangGraph for Durable `run` Orchestration—and No Checkpointer for Forms

**Decision:** Adopt LangChain/LangGraph primitives incrementally where they beat hand-written glue (`ChatOllama` structured output, `ChatPromptTemplate`, `StateGraph`, `ToolNode`). Specifically:
- `orchestration/run_graph.py` runs the full `run` pipeline as one LangGraph state graph with native `interrupt` points (CAPTCHA, document review, final review, resolve) and a `SqliteSaver` checkpointer in private `run-state.db`.
- `orchestration/form_graph.py` (`LangGraphFormToolLoop`) compiles **without** a checkpointer.

**Why:** A plain Python `for` loop handles human pauses, `Ctrl-C`, and mid-run crash recovery poorly. `SqliteSaver` lets `run --resume` pick up cleanly with zero repeated search, extraction, or writer calls. Conversely, the ephemeral form tool loop never writes checkpoints so transient DOM messages or tool transcripts can never persist to disk.

**Rejected alternatives:** Hand-rolled resume state machine inside `pipeline.py` (brittle); persisting form tool-loop messages to SQLite (unnecessary data retention risk).

---

## 5. Patchright Over Playwright for Browser Automation

**Decision:** Use Patchright (a drop-in Chromium driver fork) driving the locally installed Google Chrome channel with a persistent user profile for all browser adapters.

**Why:** Under standard Playwright, employer portals and anti-bot checks rejected sessions *even when a human sat at the keyboard and solved the CAPTCHA correctly*. Automation signals (`navigator.webdriver`, `--enable-automation`, DevTools `Runtime.enable`, bundled Chromium with a clean profile) flagged the browser itself before the human could interact. Patchright removes those driver-level leaks so a real person can complete manual verification in the visible window.

**Important scope boundary:** This is strictly so human verification works—the application never automates or bypasses CAPTCHAs.

---

## 6. Structured JD Chunking, Verbatim Grounding & JD-Hash Caching

**Decision:** Deterministically split job descriptions into labeled sections (`chunk_jd`, stripping Workday/ATS metadata footers) before calling `job-model-extract-v8` once per unique posting, verify model-returned lines verbatim against the source text, run deterministic post-verification (`verify_sponsorship` resetting unverified `not_offered` to `"unknown"`, `verbatim_keyword_recall`, and `inherit_country` posting-country fallback), and cache results in `job_model_cache` keyed by `(jd_sha256, prompt_version)`.

**Why:** Sending raw 15 KB job postings to an 8B–9B local model wastes context tokens on company boilerplate and degrades skill recall. Verbatim line verification prevents hallucinated requirements from entering matching, and hashing the JD + prompt version means re-runs cost zero extraction calls while automatically invalidating the cache whenever the prompt changes.

**Rejected alternatives:** Passing raw HTML/text directly to Ollama (high overflow and hallucination rate); multi-pass LLM extraction per section (multiplies latency and call count).

---

## 7. Group-Based Matching & W3 Ranking

**Decision:**
- Treat each requirement group (including `"A, B, or C"` `any_of` alternatives) as one unit; aliases and `implies` relations in the skill catalog count as owned, while `related_to` skills stay missing.
- Check hard gates (country authorization, sponsorship `not_offered` vs `requires_sponsorship`, clearance, strict overall minimum years with degree-or-years alternatives and midpoint length calibration on year-only résumé spans) before scoring required-group coverage (60% floor).
- Rank passing postings on each batch page using **W3** (`RANK_SCHEME` in `jobs/domain/policies.py`): required-group coverage → preferred coverage → count of met required groups → original batch order.
- Record explicit `matched`, `missing`, `years`, and `degree` fields on every `match.json` result (removing the old ambiguous `unchecked` bucket).

**Why:** Earlier flat skill lists penalized candidates for lacking two out of three alternatives in an `"or"` group, and a 2:1 weighted required/preferred formula (W1) scored only `0.6` on benchmark ranking splits versus `1.0` for W3. Explicit `matched` and `missing` lists make every score explainable to the user.

**Rejected alternatives:** 2:1 required/preferred weighted scoring (W1, worse ranking accuracy); fuzzy string similarity without a catalog DAG (false matches across unrelated tools).

---

## 8. Fact-Cited Tailoring, Document Gate & Deterministic 1-Page PDFs

**Decision:**
- Generate the résumé summary, fact-cited bullets, and cover letter in one writer call (`tailoring-draft-v4`), while Python renders contacts, employers, titles, dates, education, certifications, and languages from confirmed profile facts.
- Enforce a deterministic **Document Gate** between tailoring and the browser: hard flags (`letter_length`, `gap_admission`, `project_attribution`, `date_mismatch`, `unsupported_employer`, `status_mismatch`) get at most one automatic targeted revision and otherwise park the posting before the browser opens. Soft flags warn the user without blocking.
- Auto-fit résumés to one Letter page deterministically in `pdf_writer.py` (gentle font scaling down to 9 pt, then dropping lowest-ranked bullets by tier) and stamp `RESUME_RENDERER_VERSION` into the draft cache digest.

**Why:** Separating prose generation from factual layout guarantees the model can never corrupt dates, employer names, or contact info. Stamping the renderer version into the cache key ensures formatting fixes immediately regenerate stale drafts without needing a prompt bump.

**Rejected alternatives:** Letting the LLM output full Markdown/HTML résumés (layout drift and hallucinated headers); silently uploading flagged documents without a gate.

---

## 9. Safety-First Forms: Opaque `SecretVault`, 3-Level Field Matrix & `SubmissionGate`

**Decision:**
- Store generated site passwords and IMAP secrets exclusively in the OS Keychain under one `job-automation` service; never write secrets into SQLite, JSON, checkpoints, prompts, or traces.
- Inside the Auth + Form tool loop, passwords and email OTPs live behind ephemeral in-memory handles (`cred_N`, `otp_N`) inside `SecretVault`, with OTP handles purged immediately after entry and `SecretVault.redact()` scrubbing any browser/tool error.
- Fetch email verification and login codes via `FallbackMailPort` (MCP mail primary, IMAP fallback) with strict sender-domain matching and Python-only code extraction (zero raw email HTML in LLM context). Skip secondary 2FA/SMS and SSO-only portals fail-closed.
- Enforce the **3-level field matrix** in code: legal + hard PII are Python-only (`0` LLM overrides); non-legal open writing goes to `FormOpenWriter` at writer temperature with redacted résumé context; non-legal closed screening picks a verified DOM option at temperature `0.0`.
- Keep `SubmissionGate` and `SubmitLedger` strictly in Python with zero submit tools exposed to any model.

**Why:** Prompt instructions alone can drift or be manipulated by hostile web pages. Enforcing secret isolation, legal-field refusals, and final submit authorization in deterministic Python ensures safety holds even if a local model makes a bad tool call.

---

## 10. Append-Only Outcomes & Version-Stamped Re-Evaluation

**Decision:** Record posting outcomes in append-only `posting_outcomes` (`applied`, `parked`, `failed`, `skipped`) alongside `submit_attempts` (idempotency reservation before any click), stamping skips with the current extractor, matcher, skill-catalog, and profile versions.

**Why:** Early runs stored permanent skips in `pipeline_postings`, which meant fixing a matcher or catalog bug never re-evaluated previously skipped jobs. Version-stamped skips automatically re-check postings whenever your profile, skill catalog, matcher, or extractor improves, while terminal `applied` records remain permanently protected against duplicate applications.

---

## 11. Active Quality-Recovery Priorities

Live end-to-end testing uncovered a chain of upstream-to-downstream defects (tracked in [known-issues.md](./known-issues.md) and summarized in [project-status.md](./project-status.md)). We are fixing them strictly in **upstream-to-downstream order**:

1. **Intake reliability & truthfulness first:** Calibrate the prompt token estimator (`budget.py`), stop planned/unverified résumé items from entering confirmed skills, fix PDF bullet/category extraction, and expose city/region editing cleanly.
2. **Search paging & counts next:** After landing `grnh.se` / live ATS host classification, year-only experience midpoint calibration, and `job-model-extract-v8` post-verification, page across multiple JobSpy batches until `RUN_MAX_POSTINGS` is satisfied and expose `counts.duplicates` in run summaries.
3. **Tailoring & PDF polish:** Preserve year-only date precision (never fabricate `"Jan"`), widen the writer fact budget so roles aren't starved, align cover-letter word bounds, and clean up PDF formatting on Projects, headers, Education, and Certifications.
4. **Form navigation & reporting:** Handle cookie-consent overlays cleanly, stop treating bare `"Save"` buttons as page-advance actions, add a stuck-page progress guard, and populate timestamps and park reasons in form traces and `report.json`.

---

## 12. Live Prompt Sweep & Benchmark Trends Chart

**Decision:** Keep `read_history_rows` in `benchmarks/runner.py` (same header contract as `append_history_rows`), render `benchmarks/charts/trends.svg` deterministically over the last 30 revisions in `charts.py` (placeholder on empty history, fail closed on foreign headers), and run `bench all --live [--save-dir DIR]` in fixed order (`16-extraction`, `02-match`, `03-tailor`, `04-forms`) behind `preflight_live_bench` and `SerializedLLMPort`.

**Why:** Live model comparisons must stay isolated from committed offline docs (`--live --update-docs` and in-git `--save-dir` paths both exit with status 2), serialize calls to local Ollama, and produce comparable per-revision metrics without adding plotting dependencies.
