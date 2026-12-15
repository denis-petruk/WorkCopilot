# Project Status, Run-3 Cascade Analysis & Developer Onboarding

> **Last updated:** 2026-12-15 (`stage-36-site-login-and-mcp-mail` / Stage 36b + Live Owner Run 3 Audit)
> **Audience:** Any new contributor, reviewer, or maintainer onboarding onto `job_automation/`.
> **Status:** **Offline suite green (1,564 tests passing, 7/7 benchmark suites PASS, `ruff` + strict `mypy` clean)** · **Live end-to-end pipeline blocked by intake, matching, tailoring, and form navigation defects uncovered in Live Run 3 (`R3-F1`–`R3-F23`)**.

---

## 1. Where the Project Stands Right Now

`job_automation` is a local-first, single-candidate Python 3.13 job-application pipeline (DDD / Hexagonal Architecture, SQLite WAL, local Ollama inference, LangGraph run & form graphs, Patchright Chrome automation, reportlab 1-page PDFs, and 7 offline benchmark suites).

All **architecture foundations, LangGraph orchestration, safety gates, and offline benchmarks (Stages 01–36b)** are implemented and passing offline. However, **Live Owner Run 3** (2026-12-15, full clean-DB walkthrough from résumé PDF extraction through live job search, tailoring, and browser form opening) exposed **23 live defects (`R3-F1`–`R3-F23`)** that cascade across stages and prevent a clean end-to-end live application without manual workarounds.

### Verified vs. Broken Matrix

| Capability | Offline Verification | Live Run 3 Verification (2026-12-15) |
|---|---|---|
| **Safety & Privacy Invariants** | `1,564` tests + `0` secret leaks in `04-forms` | **PASS** — `traces 40` emitted `0` secrets, OTPs, passwords, or PII (`R2-F7`); invalid profile input echoed code only (`CR1-12`); `SubmissionGate` + `--no-submit` made `0` submit clicks; `MODEL_FORM` preflight checked before search (`R2-F12`); browser/form exit wrote `report.json` cleanly (`R2-F8`) |
| **1 · Intake & PDF Extraction (`load`)** | Synthetic extraction unit tests pass | **BROKEN** — Default `OLLAMA_NUM_CTX=16384` truncated mid-JSON (`R3-F1`); env override took `140.3 s` / `6,367` tokens (`R3-F5`), promoted 8 unverified/planned skills into confirmed profile (`R3-F9` P0), dropped `Status:` caveats (`R3-F10`), lost 9/12 skill categories + split wrapped phrases into 188 items (`R3-F6`), mis-extracted project tech stack (`R3-F7`), dropped header/role locations & degree credential (`R3-F4`, `R3-F8`), and skipped Leadership/Community (`R3-F11`) |
| **2 · Job Search & ATS Filtering (`run`)** | JobSpy adapter + site filter unit/e2e tests pass | **PARTIAL** — `site=<kind>` printed cleanly per row and `site_filtered` spent 0 calls (`R2-F18`), but `SITE_SUFFIXES` missed `grnh.se` (Greenhouse short-link) and 8+ live ATS hosts (`R3-F12`), and `RUN_MAX_POSTINGS=3` stopped after 1 JobSpy page (`10` screened, `1` tailored) instead of paging 2–3 (`R3-F16`) |
| **3 · JD Extraction & Matching** | `02-match` & `16-extraction` PASS | **BROKEN** — `total_experience_months` `.min_months` collapsed year-only résumé spans to `1.2 years`, skipping `8/10` live postings for `hard_years` (`R3-F20`); JD extraction missed 5 explicit JD skills, hallucinated `sponsorship: "not_offered"`, and leaked metadata into `requirements[]` (`R3-F23`) |
| **4 · Tailoring, Gate & PDF Writer** | `03-tailor` PASS (`render_structure` 1.0) | **BROKEN** — `facts_dropped=23/31` caused `position_fallback` (`R3-F21`); renderer fabricated `"Jan"` on year-only dates (`R3-F14`); ~203-word letter hard-parked on `DOCS:letter_length` (`230–320`) and invented commute openness (`R3-F15`); PDF printed raw `**...**` on Projects, dangling header `·`, plain Education (`R2-F6`), and omitted certification (`R3-F22`) |
| **5 · Form Fill, Auth & Observability** | `04-forms` & `07-run` auth/tool-loop PASS | **BROKEN ON EXTERNAL ATS / UNTESTED ON GREENHOUSE** — Reaching `external:jobs.citi.com` blocked on a cookie banner (`0` fields visible), `_NEXT` matched `"Save"` across 15 `MAX_PAGES` loops with 0 progress guard (`R3-F18`), `_form_trace` printed 15 blank rows (`R3-F19`), and `report.json` lost the form park reason (`R3-F19`) + double-counted `parked: 2` (`R3-F17`). Stage 33–36 Greenhouse & login/MCP-mail live paths remain untested because `grnh.se` was filtered (`R3-F12`) and Citi stalled on cookies (`R3-F18`) |

---

## 2. Documentation Map ("Start Here" for External Developers)

| Document | Purpose | Read when... |
|---|---|---|
| [README.md](../README.md) | Quickstart, layout, CLI overview, benchmark snapshot | Setting up `.venv` and running the app for the first time |
| **This file (`docs/project-status.md`)** | **Current state, Run-3 cascade analysis, 5 solutions per defect, recovery roadmap** | **Onboarding to fix bugs, understand why stages break, or plan next work** |
| [docs/architecture.md](./architecture.md) | Hexagonal boundaries, C4 diagram, package layout, LangGraph rules | Designing modules or checking allowed imports |
| [docs/workflow.md](./workflow.md) | Terminal CLI, compiled `run_graph` Mermaid diagram, matching/tailoring rules | Tracing `run` state transitions and interrupts |
| [docs/security.md](./security.md) | Hard-PII rules, `SubmissionGate`, opaque Keychain/MCP vault, 3-level field matrix | Touching LLM prompts, forms, mail, credentials, or logs |
| [docs/decisions.md](./decisions.md) | Canonical architectural & product decisions (`A01`–`A25`, `D*`, §17 hybrid policy) | Checking why a rule exists before changing behavior |
| [docs/known-issues.md](./known-issues.md) | Master backlog table (`F1`–`F48`, `R2-F1`–`R2-F18`, `CR1-*`, `R3-F1`–`R3-F23`) | Looking up defect IDs, statuses, and target tickets |
| [docs/prompts.md](./prompts.md) | Prompt version registry (AST-checked by tests) | Editing any prompt template or `*_VERSION` constant |
| [docs/persistence.md](./persistence.md) | SQLite schema (`0001`–`0006`), `run-state.db`, CAS, private artifacts | Changing tables, repositories, or run artifacts |
| [docs/runbook.md](./runbook.md) | Operator procedures (CAPTCHA pause, form errors, parked jobs, resume, RO dump) | Running live checks or debugging local DB state |
| [docs/demo-command-map.md](./demo-command-map.md) | Exact offline gate commands and CLI reference | Running G1–G3 verification checks |
| [docs/testing-benchmarks.md](./testing-benchmarks.md) | TDD rules, benchmark suites, metrics, G1–G5 gates | Adding tests or updating benchmark suites |
| [CHANGELOG.md](../CHANGELOG.md) | Chronological change log (`what`, `why`, `verified`) | Checking what landed in recent stages |

### Contributor Quickstart & Mandatory Offline Verification

All development follows strict **test-first (TDD)** with zero network, Ollama, or private-data dependencies in tests:

```bash
cd /path/to/job_automation
uv sync --locked --extra test --extra browser
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short -p no:cacheprovider
.venv/bin/ruff check src tests
.venv/bin/python -m mypy --config-file pyproject.toml --no-incremental src tests
.venv/bin/python -m job_automation bench all --update-docs
```

---

## 3. End-to-End Failure Cascade Diagram

Live Run 3 proved that defects do not fail in isolation: **intake extraction errors silently corrupt matching, tailoring, and PDF output**, while **search/chunking errors hide valid jobs and block live testing of downstream form automation**.

```mermaid
flowchart TD
    PDF["Master Résumé PDF"] --> B1["1 · Intake Budget & Parser<br/>R3-F1: 2 chars/tok clamp (5299 tok)<br/>R3-F2/F3: masked codes, raw traceback"]
    B1 -->|"env override: 140s / 6367 tok (R3-F5)"| C1["Candidate Profile Stored<br/>R3-F9 (P0): 8 planned RAG skills marked confirmed<br/>R3-F6: 9/12 categories lost, \x7f glyph, 188 fragments<br/>R3-F7/F8/F10/F11: bad tech_stack, null credential/loc, dropped caveats<br/>R3-F4: country-only header; no region prompt in CLI"]

    JS["2 · JobSpy Search (Indeed-only)<br/>R3-F16: stops after 1 page (10 jobs)<br/>R3-F12: grnh.se & 8+ ATS missed"] -->|"9 jobs reach JD/Match"| JD["3 · JD Chunk & Extract<br/>R3-F23: chunk_jd misfiles skills/metadata,<br/>misses 5 JD skills, hallucinates sponsorship=not_offered"]

    C1 -->|"year-only spans -> min_months = 1.2 yrs"| M["4 · Deterministic Match<br/>R3-F20: 8/10 skipped for hard_years"]
    JD -->|"missing skills + false sponsorship"| M

    C1 -->|"188 noisy skills + unverified RAG + year-only dates"| T["5 · Tailoring Brief & Doc Gate<br/>R3-F21: 23/31 facts dropped (position_fallback)<br/>R3-F15: 203-word letter fails 230-320 floor (r3 park)<br/>invents hybrid/onsite commute"]
    M -->|"1 eligible job (after resolve)"| T

    T -->|"approved pair"| P["6 · PDF Renderer<br/>R3-F14: fabricates 'Jan' on year-only dates<br/>R3-F22/R2-F6: raw ** on Projects, dangling ·,<br/>plain Education, omitted AWS cert"]

    P -->|"opens external ATS"| F["7 · Form & Browser<br/>R3-F18: cookie banner blocks fields;<br/>_NEXT clicks Save x15 (0 LLM calls)"]
    F -->|"parks on error/exhaustion"| R["8 · Traces & Report<br/>R3-F19: 15 blank form_page_answer rows;<br/>report.json has reason=None, detail=''<br/>R3-F17/R3-F13: parked=2 for 1 job; no duplicates count"]

    style B1 fill:#ffe5e5,stroke:#c00
    style C1 fill:#ffe5e5,stroke:#c00
    style JD fill:#fff3cd,stroke:#b8860b
    style M fill:#ffe5e5,stroke:#c00
    style T fill:#fff3cd,stroke:#b8860b
    style P fill:#fff3cd,stroke:#b8860b
    style F fill:#ffe5e5,stroke:#c00
    style R fill:#fff3cd,stroke:#b8860b
```

---

## 4. Impact Matrix (All Open Run-3 & Carried-Over Issues)

| Priority | IDs | Stage | Live Run-3 Evidence (Sanitized) | Downstream Cascade Impact | Target Ticket |
|---|---|---|---|---|---|
| **P0** | `R3-F1` | Intake budget | Default `load` truncated twice at `5,299` tokens (`done_reason="length"`) while `11,954` ctx tokens were free | **Hard blocker**: onboarding fails out of the box without manual env overrides | **37** |
| **P0** | `R3-F9` | Intake truthfulness | 8 planned/unverified RAG items promoted into confirmed `Candidate.skills` | **Truthfulness violation**: false skills passed to matcher, writer, and `resume.pdf` | **38** |
| **P1** | `R3-F2`, `R3-F3`, `R3-F4` | Intake CLI & traces | `resume_parser` masked `output_limit_reached`; `TraceAttempt.fail` had `tokens: -`; `load` dumped traceback; `profile` lacked `region` | Slow root-cause debugging; `location.region` missing on forms (`R2-F17`) | **37** |
| **P1** | `R3-F6`, `R3-F7`, `R3-F8`, `R3-F10`, `R3-F11` (`F24`, `F25`, `F32`, `F33`) | Intake PDF parsing | 9/12 skill categories lost, `\u007f` glyphs, 188 fragments; `tech_stack` captured `date · repo`; `credential`/`location`/`issuer` null; Leadership & `Status:` dropped | Pollutes `Skills: Other:`, drops real skills (`Python`, `AWS`), weakens degree/location matching & tailoring | **38** |
| **P1** | `R3-F12`, `R3-F16`, `R3-F20`, `R3-F23` (`R2-F3`, `R2-F4`, `R2-F18`) | Search, JD extract & Match | `grnh.se` missed (`27/27` filtered in Pass A); stopped after 1 page (`10` jobs); `1.2 yrs` caused `8/10` `hard_years`; missed 5 JD skills & hallucinated `sponsorship: "not_offered"` | Starves tailoring/forms of eligible postings and prevents live testing of Greenhouse & Stage 36 auth | **39** |
| **P1** | `R3-F14`, `R3-F15`, `R3-F21`, `R3-F22` (`R2-F6`, `F14`, `F23`, `F29`, `F38`) | Tailoring, Gate & PDF | Fabricated `"Jan"` dates; `23/31` facts dropped (`position_fallback`); 203-word letter parked (`230–320`); invented commute openness; raw `**` & dangling `·` in PDF | Produces ungrounded or auto-parked applications requiring manual gate override | **40** |
| **P1** | `R3-F18`, `R3-F19` (`R2-F1`) | Form & Observability | Cookie banner blocked Citi ATS; `_NEXT` clicked `"Save"` x15 (`0` LLM calls); 15 blank `form_page_answer` trace rows; `reason: None` in `report.json` | External ATS forms spin to park with zero diagnostic reason | **41** |
| **P2/P3** | `R3-F5`, `R3-F13`, `R3-F17` | Perf & Report counts | `load` emitted `6,367` tokens (`140.3 s`); `counts` lacked `duplicates` (`30` vs `27` rows) and double-counted `parked: 2` for `tailored: 1` | Slow intake; operator misreads run summary counts | **38** / **39** / **41** |

---

## 5. Detailed Cascade & Root-Cause Analysis (Every Open Issue)

Each issue below records the exact **Observation**, **Step of the application**, whether it is **Stopping next stage from quality testing**, and **5 concrete Possible solutions**.

---

### Stage 1 · Intake, Budget & Profile CLI

#### `R3-F1` (P0) — Prompt Token Overestimate Truncates Master Résumé Extraction
- **Observation:** Running default `load` failed twice (`128.3 s` + `123.7 s`, `LLMSchemaError: resume:schema_validation`). Metadata diagnostics showed the 15.8k-char résumé actually used `4,430` prompt tokens inside `OLLAMA_NUM_CTX=16384` (leaving `11,954` tokens free), yet `prompt_token_estimate` (`infrastructure/llm/budget.py:12`) uses `(len(content) + 1) // 2 + 1` (~2 chars/token = `10,573` estimated, ~2.4x overestimate), clamping `output_budget` from `8,192` down to `5,299`. Generation stopped mid-JSON at `eval_count=5299` (`done_reason="length"`). Overriding env vars succeeded at `4430/6367` tokens (`10,797 < 16,384`).
- **Step of the application:** Intake (`infrastructure/llm/budget.py` → `infrastructure/llm/resume_parser.py:175`).
- **Stopping next stage from quality testing:** **Yes — total blocker.** New users with a detailed 3–4 page master résumé cannot complete `load` at default `.env` settings, blocking `profile`, `confirm`, `run`, and all downstream stages.
- **Possible solutions:**
  1. Calibrate `prompt_token_estimate` to a realistic prose/JSON ratio (e.g., `3.3`–`3.5` chars/token plus per-message framing) instead of `2` chars/token, keeping a conservative safety margin (`overhead_tokens=512`).
  2. Use Ollama's `/api/tokenize` (or `tiktoken` fallback) when available, or auto-retry once with doubled `num_ctx`/`output_budget` when `done_reason == "length"`.
  3. Raise default `OLLAMA_NUM_CTX` for intake (`24576`) or separate `MODEL_EXTRACT_NUM_CTX` from smaller extraction tasks.
  4. Shrink `ResumeExtraction` output token footprint (`R3-F5`) so full extraction fits well under `4,000` output tokens.
  5. Chunk long master résumés by top-level heading (`Experience`, `Projects`, `Skills`, `Education`) when `safe_chars > 10,000` and merge deterministically in Python.

#### `R3-F2` (P1) — Error-Code Masking & Missing Token Counts on Failed LLM Calls
- **Observation:** When `resume-extraction-v11` hit `output_budget` (`resume:output_limit_reached`), `resume_parser.py:235-246` caught `LLMSchemaError` and overwrote `exc` with `f"resume:{code}"` where `code = "schema_validation"`, erasing the real reason; `ollama.py:381-394` dropped non-PII Pydantic `loc`/`type` errors; and `TraceAttempt.fail` (`shared/llm_trace.py:673-692`) omitted `prompt_eval_count`/`eval_count`, so `traces` printed `tokens: -`.
- **Step of the application:** LLM infrastructure & tracing (`infrastructure/llm/ollama.py`, `resume_parser.py`, `shared/llm_trace.py`).
- **Stopping next stage from quality testing:** **Partial.** Does not block execution by itself, but prevents operators/developers from diagnosing whether a failure is context overflow, truncation, or schema mismatch without custom scripts.
- **Possible solutions:**
  1. Preserve existing sub-codes (`resume:output_limit_reached`, `resume:token_usage_missing`, `resume:context_budget_exhausted`) instead of overwriting them in `resume_parser.py`'s `except (LLMError, ValidationError)` handler.
  2. Attach sanitized metadata (`done_reason`, `eval_count`, `prompt_eval_count`, `pydantic_locs`) to `LLMSchemaError` / `LLMResult` (zero raw text/PII) in `ollama.py`.
  3. Pass optional `metrics={"prompt_eval_count": ..., "eval_count": ...}` into `TraceAttempt.fail()` so `traces` displays token usage on failed calls.
  4. Record the `pydantic_locs` (field paths + error types only) in `trace_sink.py` detail for fast schema debugging.
  5. Add a unit regression test asserting `resume:output_limit_reached` and `tokens` survive into `JsonlTraceSink` when `completion_tokens >= output_budget`.

#### `R3-F3` (P2) — `python -m job_automation load` Dumps Raw Traceback
- **Observation:** `entrypoints/app.py:498-507` calls `load_resume(settings, path)` with no `try/except`, unlike `_intake.py:425` and the interactive menu (`app.py:440`), printing an unhandled Python stack trace on `DomainError`/`LLMError`.
- **Step of the application:** Direct CLI entrypoint (`entrypoints/app.py:498-507`).
- **Stopping next stage from quality testing:** **No**, cosmetic CLI UX issue, though tracebacks obscure short error codes.
- **Possible solutions:**
  1. Wrap `load` in `app.py` with the same `(DomainError, OSError, ValueError)` handler returning exit code `1` and printing `f"load: {type(exc).__name__}: {exc}"` (code only, no PII).
  2. Route `load` through `_intake.py` so every intake CLI command shares one error boundary.
  3. Map `LLMContextOverflow` and `LLMSchemaError` to actionable hint lines (e.g., `"hint: increase OLLAMA_NUM_CTX or OLLAMA_NUM_PREDICT"`).
  4. Add a `--debug` flag if full stack traces are wanted by developers, defaulting to clean one-line codes.
  5. Pin clean exit behavior with an offline CLI test in `tests/entrypoints/test_terminal_app.py`.

#### `R3-F4` (P1) — Country-Only Header Location & Missing `region` Prompt in Profile CLI
- **Observation:** PDF header stated `"Toronto, ON, Canada"`, yet intake stored `location: {city: null, region: null, country: "Canada"}`. In `_intake.py:324`, `gaps` explicitly excludes `city` (`if key != "city"`), and `_intake.py:165-173` (`profile` / `upfront`) has no `region` (state/province) field at all.
- **Step of the application:** Intake extraction & interactive CLI (`candidate/domain/privacy.py` / `resume_parser.py` + `entrypoints/_intake.py`).
- **Stopping next stage from quality testing:** **Partial.** Leaves `location.region` null, causing state/province fields on ATS forms (e.g., Greenhouse/Workday) to fall back or go missing (`R2-F17`, `F32`).
- **Possible solutions:**
  1. Add `"region"` (`State / Province`) to `_FIELDS` and `_KEY_PATH` in `_intake.py` so `profile` and `gaps` can set/edit it interactively.
  2. Include `city` and `region` in `gaps` whenever `personal_info.location.city` or `.region` is missing (don't exclude `city` in `_GAP_FIELDS`).
  3. Parse structured `"City, Region, Country"` deterministically from the scrubbed top-3 header lines in Python before LLM extraction (`extract_and_scrub_local_pii`), keeping only non-street city/region/country.
  4. Update `resume-extraction-v11` rules/few-shot to keep `location_city` and `location_region` separate from street/postal scrubbing.
  5. Add `"region"` to `_edit_profile_interactive` in `app.py` so the interactive menu and CLI stay consistent.

#### `R3-F5` (P2) — `resume-extraction-v11` Output Bloat (`6,367` Tokens / `140.3 s`)
- **Observation:** `ResumeExtraction.__get_pydantic_json_schema__` (`resume_parser.py:104-124`) forces every property on every nested object into `"required"` (forcing explicit `null` keys on empty fields) and repeats skills both inside each position/project and in the top-level `skills` list (`188` items), yielding `6,367` output tokens (`140.3 s` on `qwen3.5:9b`).
- **Step of the application:** Résumé extraction schema (`infrastructure/llm/resume_parser.py:91-125`).
- **Stopping next stage from quality testing:** **No**, once `R3-F1` budget is unblocked, but slows every fresh `load` iteration to >2 minutes.
- **Possible solutions:**
  1. Drop the recursive `"required": list(properties)` schema override for optional/nullable fields (`null`/`[]`), emitting only present fields and defaulting absent ones in Pydantic.
  2. Stop asking the LLM to output a duplicated flat top-level `skills[]` list when entry-level skills already exist; synthesize or deduplicate top-level + section skills in Python.
  3. Extract structured sections deterministically in Python (`TECHNICAL SKILLS` bold-label lines, `EDUCATION`, `CERTIFICATIONS`) and send only unstructured prose/bullets to the LLM.
  4. Replace per-skill verbose objects/arrays with compact `{category: [skill, ...]}` mapping in the wire schema and expand to `CandidateSkill` in Python.
  5. Benchmark extraction latency & token count in `16-extraction` (or a dedicated intake bench split) against `qwen3.5:9b`.

#### `R3-F6` (P1, Reopens `F24`/`F25`) — Skill Categories Lost, `\u007f` Bullet Glyph Leaked, Wrapped Skills Split (`188` Items)
- **Observation:** Source PDF has 12 explicit bold skill categories (`Generative AI & LLM engineering`, `Backend & APIs`, `Databases & data engineering`, etc.). Extraction lost 9/12 categories (tagged `"TECHNICAL SKILLS"` or `null`), left `\u007f` (DEL control char from PDF bullet glyph) on 3 categories, and split wrapped/slash-delimited phrases into ~20+ broken fragments (`"document"`, `"processing"`, `"function"`, `"and tool calling"`, `"prompt"`, `"caching"`, `"quality"`, `"cost"`, `"model"`, `"training"`, `"Model Context"`, `"Protocol (MCP)..."`), inflating stored skills to `188`. Live Step 5 tailored `resume.pdf` then dumped 22 of these broken fragments into `Skills → Other:` while dropping `Python`, `TypeScript`, `PostgreSQL`, and `AWS`.
- **Step of the application:** PDF decoder + résumé extraction + skill cleanup (`infrastructure/documents/decoder.py`, `resume_parser.py`, `candidate/application/service.py:184-189`).
- **Stopping next stage from quality testing:** **Yes (quality blocker for Tailoring).** Pollutes the résumé `Skills` section with meaningless words (`"cost"`, `"quality"`, `"and tool calling"`) and breaks category grouping in `render_resume`.
- **Possible solutions:**
  1. Strip non-printable ASCII control chars (`\x00-\x1f`, `\x7f`) and leading PDF bullet glyphs (`•`, `·`, `\u007f`) during `LocalDocumentDecoder.decode` (`decoder.py`) and normalize wrapped lines before LLM extraction.
  2. Parse `TECHNICAL SKILLS` bullet lines deterministically in Python (`• <Category>: <comma-separated list>`) so bold categories and multi-word/slash/parenthetical items (`Model Context Protocol (MCP) client integration`, `multimodal image/document processing`) are never split across line wraps.
  3. Reject or quarantine generic single-word English fragments (`cost`, `quality`, `document`, `processing`, `model`, `training`, `and ...`) in `clean_candidate_skills` (`service.py:185`) unless present in `SkillCatalog`.
  4. Preserve canonical categories from the résumé `TECHNICAL SKILLS` section ahead of bullet-discovered skills when building `section` mapping in `service.py:184`.
  5. Add a synthetic multi-line wrapped PDF regression fixture in `tests/infrastructure/documents/` + `tests/integration/test_intake_workflow.py` asserting zero `\u007f`, zero `"and ..."` fragments, and 12/12 preserved categories.

#### `R3-F7` (P1, Reopens `F33`) — `projects[*].tech_stack` Captures Date + Repo URL Header
- **Observation:** All 3 projects in the PDF have explicit `Technologies: ...` lines, yet extracted `projects[0..1].tech_stack` captured `"2026 – Present · github.com/..."` and `projects[2].tech_stack` was `null`. Tailored `resume.pdf` rendered that date/URL string in the `tech_stack` slot.
- **Step of the application:** Résumé extraction (`infrastructure/llm/resume_parser.py`, `resume_few_shot.json`).
- **Stopping next stage from quality testing:** **Partial (Tailoring output defect).** Tailored résumé prints project dates/links where technologies belong and fails to display project tech stacks cleanly.
- **Possible solutions:**
  1. Add explicit field rule + few-shot example in `resume_parser.py` / `resume_few_shot.json` distinguishing `Technologies:` lines (`tech_stack`) from project `dates` / `links`.
  2. Post-process `projects[*].tech_stack` in `validate_and_normalize_extraction` to reject URL/year-range headers (`github.com/`, `\d{4}\s*[–-]`) and extract any `Technologies:` line from raw project text deterministically.
  3. Add an explicit `dates` or `period` field on `Project` (or strip date headers cleanly during project block parsing) so dates don't bleed into `tech_stack`.
  4. Populate `tech_stack` from the project's `skills` list in Python if the model leaves `tech_stack` empty or malformed.
  5. Add an integration test asserting `Technologies: Python, Pydantic...` maps to `project.tech_stack` and URLs stay solely in `project.links`.

#### `R3-F8` (P1, Affects `F32`) — Missing `credential`, Role `location`, and `issuer`
- **Observation:** Against the ground-truth PDF: `education[0]` merged `"Advanced Diploma, Computer Programming & Analysis"` into `program` leaving `credential: null`; role 1's explicit `"Hamilton, Ontario, Canada"` was dropped (`positions[0].location: null`); `credentials[0].issuer` was `null` despite `"AWS Certified AI Practitioner"`.
- **Step of the application:** Résumé extraction (`infrastructure/llm/resume_parser.py`, `candidate/domain/extraction.py`).
- **Stopping next stage from quality testing:** **Partial.** Leaving `credential: null` forces degree matching (`_candidate_background`, `bootstrap.py:290`) to parse `item.program` heuristically (`Advanced Diploma` -> `associate`/`diploma`?) and drops role location on forms/PDFs.
- **Possible solutions:**
  1. Add a deterministic Python parser/normalizer that splits `"<Credential>, <Program>"` (e.g., `Bachelor of...`, `Advanced Diploma`, `Master of...`) when `credential is None`.
  2. Add a few-shot example in `resume_few_shot.json` showing `institution` + `credential` + `program` + `location` split cleanly and `issuer` derived from `"AWS Certified..."`.
  3. Extract position `City, Region, Country` from the role header metadata line (`<Location> | <Dates>`) in Python before or after LLM extraction.
  4. Map known certification vendor prefixes (`AWS`, `Google Cloud`, `Microsoft`, `Azure`) deterministically to `issuer` when `issuer is None`.
  5. Add unit tests verifying `_candidate_background` recognizes `"Advanced Diploma"` / `"Diploma"` in `degree_level()` and role locations survive intake.

#### `R3-F9` (P0) — Planned / Unverified RAG Skills Promoted to Confirmed Candidate Skills
- **Observation:** The master PDF explicitly marks RAG under `TECHNICAL SKILLS` as *"RAG — planned portfolio development: ... Implementation not yet verified"* (`p.2`) and under `CONTINUOUS PROFESSIONAL DEVELOPMENT` as *"current study and a planned production RAG portfolio project; no completed hands-on RAG implementation claimed"* (`p.4`). Extraction still promoted **8 RAG items** (`Version-aware RAG`, `embeddings`, `pgvector`, `vector and lexical retrieval`, `temporal metadata filtering`, `Reciprocal Rank Fusion`, `grounded citations`, `abstention and retrieval evaluation`) directly into confirmed `Candidate.skills`. In Step 5, two of them rendered into the live tailored `resume.pdf`.
- **Step of the application:** Résumé extraction & privacy/truthfulness validation (`infrastructure/llm/resume_parser.py`, `candidate/application/service.py`).
- **Stopping next stage from quality testing:** **Yes — P0 truthfulness blocker.** Downstream matching (`SkillCatalogService` / `prescreen`) and tailoring (`TailoringService`) assume every entry in `Candidate.skills` is confirmed experience, causing the pipeline to claim unverified skills to real employers.
- **Possible solutions:**
  1. Deterministically detect caveat/disclaimer markers in PDF lines/bullets (`planned`, `not yet verified`, `no completed hands-on`, `current study`, `learning`, `target`) during `section_skills` / preprocessing and exclude or move those items to `interests`/`learning_goals` instead of confirmed `skills`.
  2. Add an explicit `"planned_or_study"` / `"unverified"` flag or separate wire field in `ResumeExtraction` with strict system rules forbidding unverified/planned items from entering `skills[]`.
  3. Require every confirmed `CandidateSkill` without any `position_ids`/`project_ids`/`education_ids`/`credential_ids` (currently 110+ orphan skills!) to be verified against non-disclaimer lines of `TECHNICAL SKILLS` or require explicit user confirmation during `review` (`intake_status="in_review"`).
  4. Surface a dedicated `[PLANNED / STUDY]` warning in `load` and `review`/`gaps` so the candidate approves or excludes unverified skill groups before `confirm`.
  5. Add a red-first truthfulness regression test using a synthetic résumé containing `"planned portfolio — not yet verified"` + `"no completed hands-on implementation"` bullets and assert 0 leaked skills in `Candidate.skills`.

#### `R3-F10` (P1) — Explicit `Status:` Maturity Disclaimers Dropped
- **Observation:** Explicit `Status:` lines on role 2 (*"Early-stage commercial startup and research prototype; did not reach full commercial deployment"*) and project 1 (*"Public CLI prototype under active development... live verification remain pending"*) were dropped during extraction.
- **Step of the application:** Résumé extraction & candidate domain schema (`candidate/domain/models.py`, `resume_parser.py`).
- **Stopping next stage from quality testing:** **Partial.** Without stored caveats, tailoring (`tailoring-draft-v4`) can overstate a prototype startup or CLI tool as a fully deployed production system.
- **Possible solutions:**
  1. Add an optional `caveats: tuple[str, ...] = ()` or `status_note: str | None = None` field to `Position` and `Project` (migration `0007` or JSON payload) and pass it in the tailoring brief.
  2. Preserve `Status:` sentences as the final highlight or structured metadata note rather than discarding them.
  3. Instruct `tailoring-draft-v4` to respect `status_note` / prototype caveats when framing achievements.
  4. Extract `Status:` lines deterministically under each position/project block in Python.
  5. Add a tailoring grounding test ensuring prototype/research caveats are never rewritten as "production deployment".

#### `R3-F11` (P1) — Entire `TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT` Section Omitted
- **Observation:** Page 4's `TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT` section (`2022–2024`, 4 bullets + location) was completely omitted from `Candidate`, and `CONTINUOUS PROFESSIONAL DEVELOPMENT` study bullets were handled inconsistently (some promoted as confirmed skills, others dropped).
- **Step of the application:** Résumé extraction schema & prompt (`resume_parser.py`, `candidate/domain/models.py`).
- **Stopping next stage from quality testing:** **Partial.** Loses valid 2022–2024 software leadership experience and location context that could support junior/new-grad roles.
- **Possible solutions:**
  1. Add a `leadership_and_community` (or `activities`/`volunteering`) collection on `ExtractedResume`/`Candidate`, or explicitly map non-paid technical leadership sections into `projects` or `employment` with `employment_type="leadership"` / `"community"`.
  2. Update `_FULL_RULES` in `resume_parser.py` with explicit mapping instructions for `LEADERSHIP`, `COMMUNITY`, `VOLUNTEERING`, and `CONTINUOUS PROFESSIONAL DEVELOPMENT` / `COURSEWORK` sections.
  3. Parse section headers deterministically in Python (`decoder` / segmenter) and pass a section checklist into the extraction request so no heading can be silently skipped.
  4. Route `CONTINUOUS PROFESSIONAL DEVELOPMENT` certified items into `credentials[]` and uncertified study/research lines into a dedicated `learning` / `interests` list (never confirmed `skills[]`).
  5. Add an extraction completeness check comparing detected PDF section headings against extracted non-empty collections, raising a review notice (`ExtractionNotice`) if a section was dropped.

---

### Stage 2 · Job Search, ATS Classification & Run Paging

#### `R3-F12` (P1, Updates `R2-F18`) — `SITE_SUFFIXES` Misses `grnh.se` (Greenhouse) and 8+ Live ATS Domains
- **Observation:** In Pass A (`--form-site greenhouse`), posting #7 had `apply_url` host `grnh.se` (Greenhouse's official short-link domain), which `form_site()` (`jobs/domain/sites.py:25-34`) classified as `external:grnh.se` and filtered out — leaving `0` of `30` eligible postings. Live searches also hit `icims.com`, `bamboohr.com`, `dayforcehcm.com`, `workable.com`, `sapsf.eu`, `ocs.oraclecloud.com`, `applytojobs.ca`, and `recruiterbox.com`.
- **Step of the application:** Search & screening (`jobs/domain/sites.py:25-34`).
- **Stopping next stage from quality testing:** **Yes.** Blocked live Greenhouse operator checks (`S35-05` / `S36-06`) through `--form-site greenhouse` in Run 3 Pass A (`27/27` `site_filtered`).
- **Possible solutions:**
  1. Add `"grnh.se": "greenhouse"` to `SITE_SUFFIXES` in `jobs/domain/sites.py` (immediately unlocks Greenhouse short-links).
  2. Add the other observed major ATS suffixes (`icims.com`, `bamboohr.com`, `dayforcehcm.com`, `workable.com`, `sapsf.eu` / `successfactors.com`, `ocs.oraclecloud.com` / `oraclecloud.com`, `recruiterbox.com`, `applytojobs.ca`) as named `SiteKind` or normalized ATS families.
  3. Resolve `grnh.se` / short-redirect apply links during JD resolution (checking final redirect host `job-boards.greenhouse.io` before classifying `form_site_landed`, and optionally before filtering when explicit `--form-site` is requested).
  4. Add multi-board JobSpy provider support (or Greenhouse/Lever/Ashby board feeds beyond Indeed) so `run` isn't restricted to Indeed's outbound links (`R2-F18`).
  5. Unit-test `grnh.se` and subdomain matching in `tests/unit/jobs/test_form_sites.py` (keeping strict host-suffix matching against path/query spoofing).

#### `R3-F13` (P3) — Missing `duplicates` Counter in `report.json` & Terminal `counts`
- **Observation:** In Pass A, terminal & `report.json` `counts` showed `screened: 30, site_filtered: 27` while only `27` numbered posting lines printed (`1..27`), because 3 in-batch duplicates returned at `precheck` without a visible `duplicates` count.
- **Step of the application:** Run reporting (`orchestration/run_graph.py`, `jobs/application/pipeline.py`).
- **Stopping next stage from quality testing:** **No**, reporting clarity issue.
- **Possible solutions:**
  1. Add `duplicates: int = 0` (and `skipped: int = 0`) to `RunCounts` in `pipeline.py` and increment it in `run_graph.py` when `precheck_route` returns `"duplicate"`.
  2. Print `"duplicate"` or include skipped/duplicate summary counts in the final CLI summary JSON.
  3. Reconcile `screened == len(unique_postings) + duplicates` as an invariant in `test_run_graph_topology.py` / `07-run`.
  4. Separate `discovered` (raw rows seen) from `screened` (unique postings evaluated) in `RunCounts`.
  5. Document exact field definitions in `docs/persistence.md`.

#### `R3-F16` (P1, Refines `R2-F3`) — `run` Stops After 1 JobSpy Page Instead of Paging to Fill `RUN_MAX_POSTINGS`
- **Observation:** With `RUN_MAX_POSTINGS=3` and `JOBSPY_MAX_REQUESTS=3`, Pass B fetched only **1 JobSpy page** (`screened: 10`), skipped `9` at `match`, tailored `1`, and exited with `loop_stop: "ranked_exhausted"` instead of requesting pages 2–3 to find 2 more eligible postings. (Note: why Pass A screened `30` while Pass B screened `10` is that Pass A's 30 were all `site_filtered` inside `score_posting`/`fetch_page` paging, whereas Pass B found 1 eligible posting on page 1 and stopped paging once `rank` ran!)
- **Step of the application:** Run graph paging & loop edges (`orchestration/run_graph.py`, `orchestration/run_edges.py`).
- **Stopping next stage from quality testing:** **Yes.** Prevents testing multi-posting `RUN_MAX_POSTINGS=3` workflows (`R2-F3`) whenever page 1 yields only 1 eligible posting.
- **Possible solutions:**
  1. Allow `rank` / `record` in `run_graph.py` / `run_edges.py` to loop back to `fetch_page` whenever `tailored < run_max_postings` and `requests_used < max_requests` (and the previous page wasn't empty), rather than ranking once after the first eligible hit.
  2. Accumulate eligible postings across up to `max_requests` JobSpy pages (or until `eligible >= run_max_postings * 2`) before entering `rank` → `tailor`.
  3. Make `PAGE_SIZE` / `results_wanted` configurable or larger (`20`–`30` per JobSpy request) so one request covers more postings without extra HTTP round-trips.
  4. Only emit `loop_stop = "ranked_exhausted"` when `requests_used >= max_requests` OR JobSpy returns 0 new unseen postings.
  5. Add a `11-pipeline` regression case where page 1 has 1 eligible + 9 skips and page 2 has 2 eligible postings, asserting `RUN_MAX_POSTINGS=3` fetches page 2 and tailors all 3.

---

### Stage 3 · Job Description (JD) Extraction & Cascade Logic (`R3-F23`, Deep Dive)

Examining the actual live artifacts for posting #10 (`jd.json` → `chunks.json` → `job.json` → `match.json` → `writer_raw.json`) reveals a **four-link failure chain inside JD chunking and `job-model-extract-v7`**:

```mermaid
flowchart LR
    JD["jd.json (Raw Posting)<br/>Has: 'Required Skills, Experience, and Competencies'<br/>Has: event-driven, RDBMS, API dev, DevOps/CI/CD, Agile/Scrum<br/>Has ZERO mention of visa/sponsorship"] --> CH["chunk_jd() (job_inference.py:214)<br/>1. 'Required Skills...' maps to skills='' -> requirements=''<br/>2. 'Job Family Group / Time Type' leak into skills<br/>3. keywords='CI/CD, CI/CD pipelines, Docker' (misses Python/React!)"]
    CH --> EXT["job-model-extract-v7 (9B Ollama)<br/>1. _EXAMPLE_MODEL has sponsorship='not_offered' -> HALLUCINATES it<br/>2. Misses 5 explicit JD skills<br/>3. Keeps metadata lines in requirements[]<br/>4. Leaves countries=[]"]
    EXT --> MAT["match_job() + Tailoring<br/>1. Wrong matched/missing counts (2/2 instead of true stack)<br/>2. False sponsorship gate state<br/>3. Tailoring brief misses RDBMS/API/Agile/CI/CD asks"]
```

#### `R3-F23` (P1) — `chunk_jd` Misfiling, Hallucinated `sponsorship: "not_offered"`, Missed Skills & Metadata Leak
- **Observation:** Comparing live `jd.json`, `chunks.json`, and `job.json` for posting #10:
  1. **Heading misfiling:** `"Required Skills, Experience, and Competencies"` mapped to `chunks.skills`, leaving `chunks.requirements == ""`, while `Job Family Group: Technology / Job Family: Applications Development / Time Type: Full time` leaked into `chunks.skills` and then into `job.json["requirements"]`.
  2. **Sparse `keywords` anchor:** `chunks.keywords` listed only `"CI/CD, CI/CD pipelines, Docker"`, missing `React` and `APIs` even though both were in the JD and catalog (due to `R3-F6` catalog/skill pollution or word-boundary matching on `"REST APIs"` vs `"API development"`).
  3. **5 explicit JD skills missed:** `job.json["required_skills"]` captured `Java, Angular, React, Kubernetes, Docker, Apache Kafka`, but **dropped 5 explicit requirements** present in `chunks.skills`: `Agile/Scrum`, `event-driven architectures`, `RDBMS / database design`, `API development / application security`, and `DevOps / CI/CD pipelines` (even though `CI/CD` was explicitly in `chunks.keywords`!).
  4. **Sponsorship hallucination (zero evidence):** `job.json` recorded `"sponsorship": "not_offered"` even though `jd.json` contains **zero** mention of `"sponsor"`, `"visa"`, or `"work permit"` (only EEO boilerplate). Cause: `_EXAMPLE_CHUNKS` / `_EXAMPLE_MODEL` (`job_inference.py:104-110`) has a single few-shot example where `sponsorship="not_offered"`, biasing the 9B model to emit `"not_offered"` by default, with zero deterministic post-check verifying a visa/sponsorship cue exists in the source text!
  5. **Missing country:** `countries: []` despite Mississauga / CAD salary context.
- **Step of the application:** JD chunking & extraction (`infrastructure/llm/job_inference.py:214-243`, `_JOB_MODEL_RULES`, `_EXAMPLE_MODEL`, and post-extraction refinement).
- **Stopping next stage from quality testing:** **Yes (corrupts Match & Tailoring quality).** Causes inaccurate `coverage` scores, hides matching requirements (`RDBMS`, `CI/CD`, `API development`, `Agile/Scrum`) from the tailoring brief, and fabricates `sponsorship="not_offered"` which can wrongly trigger skipping or bad form/tailoring context.
- **Possible solutions:**
  1. **Add deterministic post-LLM verification for `countries`, `sponsorship`, and `clearance_required`:** reset `sponsorship` to `""` unless a regex cue (`\b(visa|sponsor|sponsorship|work permit|TN|H-?1B|LMIA)\b`) appears in `jd_text` (same pattern as `evidence_lines`), blocking hallucinations with 0 extra LLM calls.
  2. **Add a second negative/neutral few-shot example in `job_inference.py`** where `sponsorship == ""`, `countries == ()`, and metadata footer lines are ignored (balancing the current single `"DE"` / `"not_offered"` example).
  3. **Harden `chunk_jd` stop-headings and skill matching:** treat `"Job Family Group:"`, `"Time Type:"`, `"Primary Location"`, `"Most Relevant Skills"`, `"Other Relevant Skills"`, and `"Automated Processing and AI"` as dropped/metadata sections (not `skills`/`requirements`), and preserve `"Required Skills..."` lines cleanly.
  4. **Ensure every `chunks.keywords` hit from `requirements`/`skills` is audited against extracted `required_skills` / `preferred_skills`:** either surface missed catalog hits deterministically or instruct `job-model-extract-v7` explicitly to extract concepts like `CI/CD`, `Agile/Scrum`, `RDBMS`, `REST/API development`, and `event-driven architecture`.
  5. **Infer `countries` deterministically from job search/location metadata (`location` arg / `Toronto, ON, CA` → `CA`) when JD text omits country**, keeping JD-stated restrictions authoritative when present.

---

### Stage 4 · Matching & Years of Experience

#### `R3-F20` (P1, Reopens `R2-F4`) — `total_experience_months` Uses `.min_months` on Year-Only Dates, Skipping 8/10 Postings
- **Observation:** In Pass B, **8 of 10** screened postings skipped at `match` for `reason: "hard_years"` (with `detail: ""`), while posting #10's `match.json` revealed `"years": {"required": 1.0, "candidate": 1.2, "status": "met"}`. Inspection of `skills/domain/resolver.py:175` (`total_experience_months`) shows it returns `calculate_experience_bounds(...).min_months`: year-only résumé spans (`2021–2022` ≈ 1 mo lower bound, `2024–2025` ≈ 1 mo lower bound, `2025–Present` ≈ 12 mo) collapsed ~3+ years of employment down to `14 months` (`1.2 years`). Any 2+ or 3+ year junior/mid posting therefore auto-skipped as `hard_years`.
- **Step of the application:** Matching & qualification resolution (`skills/domain/resolver.py:159-175` → `entrypoints/bootstrap.py:287` → `jobs/domain/policies.py`).
- **Stopping next stage from quality testing:** **Yes — major funnel bottleneck.** Skips 80% of live postings before tailoring or forms, forcing empty runs and hiding form-stage defects.
- **Possible solutions:**
  1. Use midpoint or inclusive calendar-year bounds (or separate `min_months` / `max_months` / `likely_months`) for `total_experience_months` when matching `hard_years`, or treat a `hard_years` gap where `max_months >= required_months` as `uncertain`/`advance` rather than an automatic hard skip.
  2. Extract month-level precision (`YYYY-MM`) wherever present on the résumé (or let the user confirm exact start/end months during `profile` / `review`) while still preserving year-only display (`R3-F14`).
  3. Populate `PostingOutcome.detail` on every `hard_years` / `skills_below_60` skip with the exact numeric comparison (e.g., `"required=2.0 candidate=1.2(min)-3.0(max)"`) so `report.json` explains skips transparently.
  4. Calibrate `hard_years` margin tolerance (e.g., allow postings requiring up to `candidate_years + 1` or when `required_years <= 2` to advance with a low-priority rank penalty instead of a hard skip, per junior/new-grad matching).
  5. Audit the 8 Pass B `hard_years` postings to check if JD extraction (`job-model-extract-v7`) misread preferred years or project years into `min_years` (`R2-F4`) and add regression cases to `02-match` / `11-pipeline`.

---

### Stage 5 · Tailoring, Document Gate & PDF Rendering

#### `R3-F14` (P1) — Résumé Renderer Fabricates `"Jan"` on Year-Only Dates
- **Observation:** Stored `Candidate` employment dates were year-only strings (`"2025"`, `"2024"`–`"2025"`, `"2021"`–`"2022"`), matching the source PDF. Yet tailored `resume.pdf` rendered **`Jan 2025 – Present`**, **`Jan 2024 – Jan 2025`**, and **`Jan 2021 – Jan 2022`**, fabricating precision that wasn't on the résumé.
- **Step of the application:** Tailoring domain renderer (`tailoring/domain/documents.py`).
- **Stopping next stage from quality testing:** **Yes (truthfulness defect).** Generates inaccurate dates on tailored PDFs and conflicts with the zero-fabrication product invariant.
- **Possible solutions:**
  1. Preserve input string precision in `render_resume`: render `YYYY` as `YYYY`, `YYYY-MM` as `Mon YYYY`, and `YYYY-MM-DD` as `Mon YYYY` (never default missing month to `01` / `Jan` for display).
  2. Store an explicit `DatePrecision` (`year`, `month`, `day`) or parse `len(date_str) == 4` directly in the date formatter.
  3. Add a deterministic check in `check_documents` flagging any `"Jan "` appearance in rendered output when no input position uses `-01`.
  4. Format `Projects` dates consistently (or keep them in a right-aligned column like `Experience` instead of inline bold/URL text).
  5. Add unit tests for `YYYY`, `YYYY-MM`, and `"Present"` formatting in `tests/unit/tailoring/`.

#### `R3-F21` (P2, Confirms `F14`) & `R3-F15` (P1, Reopens `F23`, `F29`, `F38`) — Brief Cuts 23/31 Facts, `position_fallback`, Letter Word-Count Gate & Unconfirmed Commute Claim
- **Observation:**
  - `traces 40` showed `tailoring-draft-v4` ran with `brief_chars=5640, fact_count=8, facts_dropped=23` while consuming only `1,838`–`2,101` prompt tokens out of `16,384` `num_ctx` (`R3-F21`).
  - Because Roles 2 & 3 had their facts dropped from `draft.resume.positions`, the résumé fell back to `position_fallback` (1 verbatim bullet each) and omitted the extracted AWS certification (`R3-F15`).
  - Positively, `draft.letter` (r1) fabricated Scrum/stand-ups/QA and the gate caught and removed it in `revision.letter`. However, `revision.letter` (~203 words, clean 4-paragraph prose) still failed `LETTER_WORDS = (230, 320)` (`documents.py:31`) through `r3` and **parked** (`DOCS:letter_length`), while inventing *"I am based in Toronto and open to hybrid or onsite roles across the GTA"* (unconfirmed commute preference, `F17`/`F38`).
- **Step of the application:** Tailoring brief builder, writer prompt & document gate (`tailoring/application/service.py`, `tailoring/domain/documents.py`, `infrastructure/llm/tailoring.py`).
- **Stopping next stage from quality testing:** **Yes.** Every posting with a concise ~200-word cover letter parks at the document gate (`DOCS:letter_length`) unless manually forced through `resolve`, and tailored résumés lose 2/3 of experience depth.
- **Possible solutions:**
  1. Increase `_FACTS_CAP` (`3,600` → e.g. `6,500`–`8,000` chars) and `context_limit` (`8,192` → `settings.llm_num_ctx`) in `tailoring.py`, guaranteeing at least 2–3 ranked facts per position and pinning extracted `credentials[]` so no role triggers `position_fallback`.
  2. Relax `LETTER_WORDS` lower bound from `(230, 320)` to `(170, 320)` (or `(180, 320)`), or make `letter_length` a soft warning flag rather than a hard `DOCS:letter_length` park at `180–229` words.
  3. Add explicit `letter_word_target` guidance (`"Write 240-290 words across 4 paragraphs"`) + length check in `revision` feedback (`r1`/`r2`) so the writer knows exact word delta (`"currently 203 words; expand by ~45 words using real facts"`).
  4. Add a deterministic commute/work-mode claim check (`hybrid`, `onsite`, `relocate`, `willing to commute`) in `check_documents` unless explicitly confirmed in `JobPreferences` (`F17`/`F38`), and forbid inventing work-mode preferences in `_WRITER_PROMPT`.
  5. Rework `Skills` rendering in `render_resume` to preserve canonical categories without dumping 22 `Other:` fragments, prioritizing JD-matched confirmed skills first.

#### `R3-F22` (P1, Folds in `R2-F6`) — PDF Renderer Prints Raw `**...**` on Projects, Dangling `·`, Plain Education & Omits Certification
- **Observation:** Inspecting the rendered Step 5 `resume.pdf` screenshot:
  1. Both Project headings printed literal markdown asterisks (`**MuscleCuties — ...**` and `**WorkCopilot — ...**`) because `pdf_writer.py` only parses `_ROLE` (`**Title**, Company (dates)`) in Experience, not `**Title** · ...` in Projects.
  2. The 5-part contact line wrapped onto line 2, leaving a dangling trailing `·` at the end of line 1 (`github.com/... ·`).
  3. `Education` rendered as two flat body paragraphs with inline `(2026-06)` / `(2023)` instead of right-aligned italic dates matching `Experience` (`R2-F6`), and Certifications were missing.
- **Step of the application:** PDF writer & résumé markdown contract (`infrastructure/documents/pdf_writer.py`, `tailoring/domain/documents.py`).
- **Stopping next stage from quality testing:** **Partial (Deliverable quality defect).** Produces visually broken PDFs that cannot be safely auto-submitted without manual cleanup.
- **Possible solutions:**
  1. Parse `**Project** · ...` (and `**Cert** ...`) in `pdf_writer.py` using `_row()` or ReportLab `<b>...</b>` tags instead of `_esc()` literal asterisks.
  2. Format the header contact line as two intentional centered lines (or non-breaking middot pairs `· item`) so line breaks never leave a trailing `·`.
  3. Render `Education` and `Certifications` sections with the exact `_row(left, date, ...)` two-column layout and hanging-indent sub-lines (`Coursework:` / `Issuer:`) required by `R2-F6`.
  4. Always render extracted `credentials[]` in `render_resume` under `## Certifications` whenever present on `Candidate`.
  5. Expand the `render_structure` parity tests in `tests/infrastructure/documents/test_pdf_writer.py` and `03-tailor` to verify zero literal `**`, zero trailing `·`, right-aligned Education/Cert dates, and non-empty Certifications output.

---

### Stage 6 · Form Navigation, Cookies & Observability/Reports

#### `R3-F18` (P1) — Cookie Banner Blocks Page, `_NEXT` Clicks `"Save"` x15 With No Progress Guard
- **Observation:** On `external:jobs.citi.com`, a cookie-consent overlay blocked the application page (0 visible application fields). `FormService.fill` (`forms/application/service.py:564`) looped `15` times (`MAX_PAGES`), running `0` form LLM calls (`tool_loop` skipped/did nothing on 0 fields), while `_NEXT = re.compile(r"next|continue|save", re.IGNORECASE)` (`chrome_page.py:218`) matched a `"Save"` button instead of an actual step-advance button. After manual cookie acceptance, the page hit `"Save"` and closed/parked.
- **Step of the application:** Browser page adapter & form loop (`infrastructure/browser/chrome_page.py`, `forms/application/service.py:564-700`).
- **Stopping next stage from quality testing:** **Yes.** External ATS pages with cookie banners or `"Save"` buttons spin for 15 empty cycles and park instead of filling or failing fast with a clear reason.
- **Possible solutions:**
  1. Add deterministic cookie-banner handling (`Accept all cookies` / `Accept` / `I agree` button detection inside visible cookie dialogs/banners before field snapshotting, without clicking marketing/signup buttons).
  2. Remove `save` from `_NEXT` (`r"^(?:next|continue|proceed|save and continue)\b"` instead of bare `save`), so `"Save"` / `"Save Job"` is never treated as `"Advance to next form page"`.
  3. Add a stuck-page / zero-progress guard in `FormService.fill`: if `(url, field_ids, auth_controls)` is unchanged across 2 consecutive loop iterations (or 0 fields and 0 auth controls twice in a row), stop immediately and park with an explicit `FORM_BLOCKED` / `NO_PROGRESS` reason instead of looping 15 times.
  4. Expose a safe non-submit `dismiss_cookie_banner` or `click_navigation` inspection inside `FormToolbox` when `fields == []` and visible blocking overlays exist.
  5. Add a synthetic Playwright/Patchright fixture in `tests/infrastructure/browser/test_chrome_page.py` + `tests/unit/forms/` with a blocking cookie modal + `"Save"` button to verify fast dismissal or clean 2-step `FORM_BLOCKED` park.

#### `R3-F19` (P1, Reopens `R2-F1`) & `R3-F17` (P2) — Blank `form_page_answer` Trace Rows, Missing Form Park Reason & Double-Counted `parked`
- **Observation:**
  1. `_form_trace` (`bootstrap.py:411-419`) writes `record({"event": event, **fields})` directly to `JsonlTraceSink.record_direct`, omitting `ts`, `workflow`, `model`, `tokens`, `ms`, and putting all counts (`fields`, `resolved`, `calls`, `reasons`, `form_tool_outcome`) in top-level keys rather than `trace_meta`/`error`. `print_traces` (`app.py:171-187`) therefore prints 15 blank `form_page_answer` rows with empty timestamp/workflow/detail (note event name also truncated 16 chars from `form_page_answers` → `form_page_answer`).
  2. `report.json` recorded posting #10 as `last_step: "form", status: "parked", reason: None, detail: "", gate: None` even though CLI `next_step` tells the owner *"The reasons are in report.json"*.
  3. `counts` showed `eligible: 1, tailored: 1, parked: 2` (`R3-F17`) because the single posting was counted once when it parked at the doc gate and again when it parked at `form` after owner `resolve`.
- **Step of the application:** Form tracing & run report assembly (`entrypoints/bootstrap.py:411-419`, `entrypoints/app.py:166-187`, `orchestration/run_graph.py`).
- **Stopping next stage from quality testing:** **Partial (Observability blocker).** Operators cannot tell from `traces` or `report.json` why a form parked or what happened on each page.
- **Possible solutions:**
  1. Emit proper `ts` (UTC ISO-8601 `Z`), `workflow="forms"`, and `trace_meta={...}` (or `detail` summary string of `fields`/`calls`/`reasons`/`form_tool_outcome`, zero PII) inside `_form_trace` (`bootstrap.py`), and widen the `event` column in `print_traces`.
  2. Propagate `FillStep.reasons` (e.g., `FORM_BLOCKED:cookie_banner`, `MAX_PAGES`, `TOOL_BUDGET_EXHAUSTED`, `MISSING:...`) into `PostingOutcome.reason` and `detail` on form parks in `run_graph.py`.
  3. Deduplicate `counts` by final per-posting outcome in `RunReport` (so 1 posting resolved from doc-park to form-park counts as `parked: 1`, matching `len(unique_postings)`).
  4. Include `report.json` path & sanitized per-posting `reason` directly in the terminal `next_step` / per-posting summary lines.
  5. Add integration assertions in `tests/integration/test_run_with_forms.py` verifying non-empty `ts`/`workflow`/`detail` on form traces, non-empty `reason` on parked form outcomes, and `counts.parked == 1` across `resolve` → form park.

---

## 6. Where We Are Going (Recovery Roadmap & Run-4 Exit Gate)

To unblock end-to-end live runs cleanly, Run-3 defects cluster into **5 bounded, test-first delivery tickets (Stages 37–41)**, followed by **Live Run 4 verification** and **Stage 42**:

```mermaid
flowchart LR
    T37["Stage 37: Intake Reliability & Observability<br/>(R3-F1..R3-F4)"] --> T38["Stage 38: Intake Truthfulness & PDF Parsing<br/>(R3-F5..R3-F11, F24, F25, F32, F33)"]
    T38 --> T39["Stage 39: Search ATS, Paging, JD Extract & Years<br/>(R3-F12, R3-F13, R3-F16, R3-F20, R3-F23)"]
    T39 --> T40["Stage 40: Tailoring Grounding, Dates & PDF Layout<br/>(R3-F14, R3-F15, R3-F21, R3-F22, R2-F6)"]
    T39 --> T41["Stage 41: Form Cookies, Stuck-Page & Reports<br/>(R3-F17..R3-F19, R2-F1)"]
    T40 --> R4["Live Owner Run 4 Gate<br/>(Greenhouse + External + Login/MCP)"]
    T41 --> R4
    R4 --> T42["Stage 42: Benchmark History Hygiene & BlockerPolicy"]
```

### Live Run 4 Exit Criteria ("What Done Looks Like")
1. Default `.venv/bin/python -m job_automation load <master_resume.pdf>` completes with **0 env overrides**, **0 unverified/planned skills** in `Candidate.skills`, **0 `\u007f` / word fragments**, **0 dropped sections**, and full `city`/`region`/`country` editable in `profile`/`gaps`.
2. `RUN_MAX_POSTINGS=1 ... --form-site greenhouse --no-submit` detects `greenhouse.io` and `grnh.se`, reaches a real Greenhouse form, fills all fields with **0 missing answers** (`S35-05`), and stops cleanly before submit.
3. Unfiltered `RUN_MAX_POSTINGS=3 ... --no-submit` pages across `JOBSPY_MAX_REQUESTS`, matches fairly (`hard_years` calibrated, `0` hallucinated `sponsorship`), tailors clean 1-page PDFs (year-only dates preserved, `0` raw `**`, `0` dangling `·`, styled Education & Certifications, cover letter passes gate), handles cookie banners / login / MCP mail without spinning (`S36-06`), and writes readable timestamps, reasons, and deduplicated counts to `traces` and `report.json`.
