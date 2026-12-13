# Decision Register — Current Authority

> **Scope / Area:** Approved product decisions (`A01`–`A25`, `OD-01`–`OD-44`), Engineering Foundation decisions (`D16`–`D26`), Stage 1 input decisions (`RI-D01`–`RI-D15`), proposed technical details (`P01`–`P09`), and deferred items (`LEGACY-D01`, `LEGACY-D02`)
> **Product Stage:** Intake, skill intelligence, batch job search and requirements extraction are implemented; the five-stage [terminal workflow](./workflow.md) is the delivery target. See the search verification record (historical; not part of this repository) for current evidence.
> **Claim Status:** `A` = approved; `P` = proposed; `D` = deferred; `S` = superseded (kept for history, see the replacing row). Implementation evidence is recorded separately from approval.
> **Owner:** `owner` (decision authority and register maintenance)
> **Applicable Decision & Acceptance IDs:** `A01`–`A25`, `D16`–`D26`, `EF-AC01`–`EF-AC13`, `RI-D01`–`RI-D15`, `AC07`, `A05`, `AC06`, `AC08`, `AC11`, `P01`–`P09`, `LEGACY-D01`, `LEGACY-D02`
> **Current Links:** [architecture.md](./architecture.md) · [product.md](./product.md) · [acceptance-matrix.md](./acceptance-matrix.md) · [workflow.md](./workflow.md) · [persistence.md](./persistence.md) · [security.md](./security.md) · [testing-benchmarks.md](./testing-benchmarks.md)

---

## 1. Governance Rules

Latest explicit owner decisions override older docs. **A** = approved behavior; **P** = proposed technical detail requiring design validation; **D** = deferred. **No change may silently promote `P` or `D` to `A`.** Policy approval and implementation evidence are recorded separately. See [source-notes.md](./source-notes.md). Conflicts between approved requirements are documented with both references and escalated to the owner.

---

## 2. Core Product Decisions (`A01`–`A25`, `P01`–`P09`, `LEGACY-D01`–`LEGACY-D02`)

| ID | Status | Decision / Normative Source |
|---|---|---|
| `A01` | `A` | Single-user local job assistant; one active `Candidate`; [product.md](./product.md) |
| `A02` | `A` | Domain-first DDD, Hexagonal, Modular Monolith, Event-Driven notification approach; [architecture.md](./architecture.md) |
| `A03` | `A` | Python; FastAPI and React/TS/Electron are a possible improvement, not planned (`2026-12-12`, desktop shell and API dropped), Pydantic, Ollama/ChatOllama, LangGraph (not in code today; target per `A12-R24`), Patchright (replaces Playwright, `2026-12-12`), JobSpy, MCP; [architecture.md](./architecture.md) |
| `A04` | `A` | Native `sqlite3`, one DB, hybrid Candidate JSON + relational records, migrations, WAL, no ORM; [persistence.md](./persistence.md) |
| `A05` | `A` | Candidate `schema_version`/`revision`, direct entities, stable merge, Interests; **scoped supersession on standalone `Achievement` for Stage 1 by `RI-D10`**; [product.md](./product.md), [acceptance-matrix.md](./acceptance-matrix.md) |
| `A06` | `A` | Skill/relationship/experience contract and pure resolver, no missing-skill questions; [workflow.md](./workflow.md) |
| `A07` | `S` (superseded by `A07-S11`) | Discover and consume one posting at a time. Expand the title only after exhaustion, with one retry when no unseen posting is found. |
| `A07-S11` | `A` | Supersedes `A07`: one bounded JobSpy batch of 10, offset paging only when the batch is used up, request cap per run; no title expansion. Owner 2026-12-10, stage-11-pipeline-redesign; [workflow.md](./workflow.md#run-transitions) |
| `A08` | `A` | Exclude applied and permanently skipped postings. Track transient skips per run. Deduplicate by employer URL or employer and requisition ID. |
| `A09` | `S` (superseded by `A09-S11`) | Hard eligibility plus unrounded weighted coverage. Below 50% drops, 50% to below 60% is a close match, 60% or above advances only when hard eligibility is met; unknown foreign-country eligibility parks before tailoring. Close matches retain their route while the country question is queued for profile enrichment. |
| `A09-S11` | `A` | Supersedes `A09`: any hard fail (country, visa, clearance, minimum years) or required-skill coverage below 60% skips; else proceed. No park, no close match. Owner 2026-12-10, stage-11-pipeline-redesign; [workflow.md](./workflow.md#search-extraction--matching) |
| `A10` | `A` | Generate factual résumé and letter together. Document review permits targeted revisions. Factuality flags alone do not block upload. |
| `A11` | `A` | One posting executes at a time, one active model call, and one terminal search. End-of-run questions are batched for selected postings. |
| `A12` | `S` (superseded by `A12-S11`) | Only two LangGraph types (`TailoringGraph`, `ApplicationGraph`; these graphs never existed in code), native `InMemorySaver`, minimal state, conditional loops, allowlisted `ToolNode` fallback; [workflow.md](./workflow.md) |
| `A12-S11` | `A` (to be superseded by `A12-R24` once approved) | Supersedes `A12` for the run path: `run` is a plain Python loop; LangGraph is not used on it. Owner 2026-12-10, stage-11-pipeline-redesign |
| `A25` | `A` | **LangChain/LangGraph first** (owner 2026-12-12): wherever a LangChain or LangGraph building block fits (prompt templates, structured output and parsers, retries and fallbacks, text splitters, graphs, interrupts, checkpointers), it is used instead of a hand-written equivalent. Python still decides; model calls stay budgeted. Applied ticket by ticket in the areas each ticket touches, not as a separate rewrite. |
| `A12-R24` | `P` | Reverses `A12-S11` (owner 2026-12-12): the run becomes a LangGraph state graph, because the job agent needs durable pauses and resumes that a plain loop handles poorly: CAPTCHA hand-off, owner document review and final-submit approval (`interrupt`), moving to the next posting after a submit or park, and resume after a crash or restart (SQLite checkpointer). Python stays the decision-maker: nodes call the existing use cases and edges are deterministic conditions; the model never chooses the route. Persistence uses a LangGraph checkpointer (owner 2026-12-12); decided 2026-12-12: ticket `stage-31-langgraph-run` (core, 3 phases): (1) graph over the current steps with no behavior change, (2) `interrupt` for CAPTCHA, document review and final submit, (3) resume via `SqliteSaver` in the private `~/.local/share/job-automation/run-state.db` plus parked/applied/failed outcomes. Scope is the whole run; intake stays outside the graph. Ticket 31 takes the queue position of the run-state ticket and absorbs its fixes. Status becomes `A` when that ticket's design is approved. |
| `A13` | `A` | `LLM` Port/Gateway/Queue + Ollama Adapter, one active call, `Application > Tailoring > Analyzer`; [workflow.md](./workflow.md) |
| `A14` | `A` | Central `BlockerPolicy` decisions; auth/verification and user questions; [security.md](./security.md) |
| `A15` | `A` | Independent document and final review controls. Final review defaults on. Turning it off explicitly authorizes automatic submission across runs, subject to the execution gate. |
| `A16` | `A` | Skip cleans up generated resume only, keeps reason/history, next job; [product.md](./product.md) |
| `A17` | `S` (superseded by `A17-S11`) | Report outcomes and recommend up to three projects and three certifications across applied and close-match jobs. Link each suggestion to relevant jobs. |
| `A17-S11` | `A` (superseded by `A17-S17`) | Supersedes `A17` for `run`: the run stops after tailoring and does not reach issue resolution or recommendations. Owner 2026-12-10, stage-11-pipeline-redesign |
| `A17-S17` | `A` | Supersedes `A17-S11`: `run` writes the tailored files as text and PDF, then continues into the form stage and ends at the final submit review (nothing is submitted without a typed yes). `--no-form` keeps the old stop after tailoring. Issue resolution and recommendations stay outside `run`. Owner 2026-12-11, stage-17-review-findings-fixes |
| `A18` | `A` | REST + SSE + `asyncio` `EventBus`, backend authoritative, no external broker; [api-events.md](./api-events.md) |
| `A19` | `A` | Constructor DI, single `entrypoints/bootstrap.py`, no DI framework or `BaseRepository`; [architecture.md](./architecture.md) |
| `A20` | `A` | Bounded transient retries; persist submission attempts and never blind-retry a click. Dedicated uncertain-outcome recovery is outside this version; [workflow.md](./workflow.md) |
| `A21` | `A` | Keychain (`job-automation.credentials.<site>`) restored as final decision, private data outside Git; [security.md](./security.md) |
| `A22` | `A` | Pydantic Settings (`AppSettings`), config policy limits; [architecture.md](./architecture.md) |
| `A23` | `A` | Four testing levels, offline synthetic, benchmark separate; [testing-benchmarks.md](./testing-benchmarks.md) |
| `A24` | `A` | Lightweight redacted logs, no standalone monitoring framework; [testing-benchmarks.md](./testing-benchmarks.md) |
| `P01` | `P` | Proposed package tree, exact class/port signatures and migration bridges; source-grounded design required. |
| `P02` | `S` (superseded by `A09-S11`) | Additional scoring refinements remain proposed. The weights of 2 for required and 1 for preferred are superseded by flat required-skill coverage in `jobs/domain/policies.py` `match_job`; the weights question is revisited in ticket 28. |
| `P03` | `P` | SQLite DDL/aliases, migration versioning, busy timeouts, exact path, connection and revision strategy. |
| `P04` | `P` | Timeout and context-cap refinements remain proposed. Cross-worker synchronization is superseded by sequential execution. |
| `P05` | `P` | Exact final submission contract details (see `OD-44` adaptive browser resolution in [security.md](./security.md)). No LLM/MCP submit capability. |
| `P06` | `P` | Electron packaging, local authentication/session binding, SSE compatibility and oversized-critical fallback implementation. |
| `P07` | `P` | Direct Keychain migration details, existing encrypted vault import, no insecure fallback. |
| `P08` | `P` | Exact feature phase plan and native client registration compatibility. Gate enforcement details of the development workspace are workspace-only, not listed. |
| `P09` | `P` | JD chunking before extraction: job extraction receives deterministic, verbatim, heading- and keyword-based chunks (`chunk_jd`) instead of the raw JD. Rationale and practices: [architecture.md](./architecture.md#7-job-extraction-context-shaping). Measured effect and promotion evidence are `TBD` until benchmark runs exist. |
| `LEGACY-D01` | `D` | Broader historical performance experiments remain deferred. The versioned terminal comparison baseline is separately approved. See [benchmark](./testing-benchmarks.md). |
| `LEGACY-D02` | `D` | Deferred multi-user, persistent graph restart recovery, cloud provider expansion, Windows/Linux credentials and extra monitoring. |

---

## 3. Engineering Foundation Decisions (`D16`–`D26`, Approved — Stage 0)

_Superseded; the original decision text is kept in the project archive, outside this repository._

## 4. Stage 1 Decisions (`RI-D01`–`RI-D15`)

> **Stage Boundary:** The Stage 1 ticket implements local intake and Candidate review. `RI-D03` reserves the separate JobPreferences contract for Stage 3; `RI-D08` excludes complex evidence tracking and defers lightweight tailoring evidence.

| ID | Status | Stage 1 Requirement Summary |
|---|---|---|
| `RI-D01` | `A` (Stage 1 input) | Hybrid master résumé: Stage 1 designs retention of original file and canonical structured facts. |
| `RI-D02` | `A` (Stage 1 input) | `Candidate` Aggregate Root includes `PersonalInfo` and `ApplicationProfile`. |
| `RI-D03` | `A` (Stage 1 input) | `JobPreferences` is a separate aggregate with `Candidate 1:N` link (contract expanded in Stage 3). |
| `RI-D04` | `A` (Stage 1 input) | Contacts and address stay local; DOB is collected upfront **outside LLM** (like all hard PII); gaps ask human. |
| `RI-D05` | `A` (Stage 1 input) | Search-time assumed work authorization never becomes a confirmed application answer. |
| `RI-D06` | `A` (Stage 1 input) | `Employment` owns `Position`. |
| `RI-D07` | `A` (Stage 1 input) | One standard primary semantic extraction LLM call; separate Extraction DTO and Domain models with deterministic validation (retry/failure designed in Stage 1). |
| `RI-D08` | `A` (Stage 1 input) | Complex Evidence/SourceFragment subsystem excluded; lightweight Tailoring Evidence deferred to Matching & Tailoring. |
| `RI-D09` | `A` (Stage 1 input) | Separate `Project` entity. |
| `RI-D10` | `A` (Stage 1 input; 2026-12-06 v2 amendment) | **Achievements live nested inside `Position` and `Project`; standalone `Achievement` is NOT introduced** (scoped supersession of `AC07` / `A05`). Under the owner-accepted 2026-12-06 `schema_version = 2` amendment, `Position` and `Project` store ordered `highlights: list[str]` replacing separate `responsibilities` and `NestedAchievement`/`Outcome`. |
| `RI-D11` | `A` (Stage 1 input) | `CandidateSkill` carries **no** `proficiency` / `proficiency_level`. |
| `RI-D12` | `A` (Stage 1 input) | Original `professional_summary` may be `null`. |
| `RI-D13` | `A` (Stage 1 input) | Simple typed qualifications (education, credentials, languages, links). |
| `RI-D14` | `A` (Stage 1 input) | Merge, stable identity, and `revision` (CAS) are mandatory Stage 1 input themes (`AC06`, `AC08`). |
| `RI-D15` | `A` (Stage 1 input) | Initial user review, edit, and confirmation required before `Candidate` becomes `ready`. |

### Scoped Supersession Cross-Reference (`AC07` / `A05` for `RI-D10`)

Owner decision `RI-D10` supersedes **only** the standalone `Achievement` clause of `A05` / `AC07` (and legacy wording in the code standards and `product.md`), preserving historical text and keeping all other `A05`/`AC07` duties intact. Under the owner-accepted 2026-12-06 scoped amendment (`resume-intake-skill-intelligence`, `schema_version = 2`), separate `responsibilities` and `NestedAchievement`/`Outcome` inside `Position` and `Project` are superseded by ordered `highlights: list[str]`, while retaining the historical Stage 1 note and zero standalone `Achievement`. See [acceptance-matrix.md](./acceptance-matrix.md).

---

## 5. Owner Clarifications & Standing Approvals

The 2026-12-07 [terminal workflow](./workflow.md) governs the delivery sequence and runtime. The extraction comparison baseline is approved as the first stage. Broader historical performance experiments remain deferred.

- **CAPTCHA (`2026-12-01`):** Automated CAPTCHA bypass is not categorically prohibited; for the current scope, encountering a CAPTCHA interrupts the workflow for human verification. Other access controls remain strictly protected.
- **Patchright replaces Playwright (`2026-12-12`):** Owner approved fully replacing Playwright with Patchright (drop-in Chromium fork) for every browser adapter, using the installed Chrome channel and the persistent profile. Reason: with Playwright the **browser itself** was blocked, whatever the person did. On application sites the CAPTCHA step failed every time, even when the owner took over the window and solved the challenge correctly by hand. Anti-bot and CAPTCHA providers score the browser session, not only the answer, and a Playwright-driven browser carries automation fingerprints that a human cannot remove from inside the window. Commonly cited signals are `navigator.webdriver = true`, the `--enable-automation` launch flag, the Chrome DevTools Protocol `Runtime.enable` leak, and the fingerprint of the bundled Chromium build with a fresh empty profile. A session flagged as automated is rejected regardless of who solves the challenge. Patchright is a drop-in Playwright fork that patches these leaks at the driver level. Used with the installed Chrome channel and a persistent profile, the session looks like an ordinary user's browser, so a person can actually pass the challenge. Scope is unchanged: the tool never solves or bypasses CAPTCHAs; the run pauses and a human completes the verification (`A`/safety rules). Evidence: the audited 2026-12-12 run parked on `CAPTCHA_TIMEOUT`, while other runs that day hit form errors (context destroyed, `Locator.fill` timeout, a false "MISSING: Email address" park); all on Playwright, before the Patchright commit. A live form run on Patchright is the pending operator check that confirms the fix (PR #30). Delivered by `stage-22-patchright`.
- **Standing gate approval (`2026-12-03`):** workspace-only, not listed.
- **Stage 2 Merge, v2 Simplifications, LangChain-Only LLM & Cleanup Reconciliation (`2026-12-06`):** Owner authorized merging Stage 2 Skill Catalog & pure qualification resolver (`skills/domain/resolver.py`) (`AC10`–`AC12`, `OD-09`–`OD-13`, `OD-34`) with the five Candidate/wire simplifications (`IntakeGap.detail` without `LegacyMigrationNotice`, flat `Candidate.interests`, 6-field `Location`, plain-string section-local skills on wire DTOs, Python-derived `is_current`), ordered `highlights: list[str]` (`RI-D10` amendment), exclusive LangChain `ChatOllama` routing via `LLMPort`, and dead-code cleanup reconciliation (removing unused legacy trace helpers and obsolete static assets) in the Stage 1–2 design and plan records (historical; not part of this repository). `P01`–`P09` remain `P` and `LEGACY-D01`/`LEGACY-D02` remain `D`.
- **Desktop shell dropped from the plan (`2026-12-12`):** Owner decided the React/TypeScript/Electron desktop shell (`A03` UI part, `P06`) is not needed now. It moves to possible improvements; the product stays a terminal application. No code exists, so nothing is removed.
- **FastAPI, REST/SSE, EventBus and Electron trust boundary (`2026-12-12`):** possible improvement, not planned (owner decision D3).

---

## 6. Stage 25 Résumé Renderer Decisions (`D1`–`D12`, ticket `stage-25-resume-renderer`, `2026-12-13`)

Status `A` = in force; `S` = superseded by the row named in the decision text. Each row states the problem, the outcome it serves and the options rejected.

| ID | Status | Decision | Why | What for | Rejected options | Ticket | Date |
|---|---|---|---|---|---|---|---|
| D1 | A | F28 (fill the résumé to one page) and F34 (link prefix, headline) are not covered; they move to a follow-up ticket. | The ticket's out-of-scope list excludes F28 (`MAX_*` caps) and F34. F28 needs page-fill measurement across the PDF writer, which is beyond the renderer section change. | A small stage with no new model calls and no 03-tailor regression; F28 and F34 stay open in `known-issues.md`. | A fill-to-page loop now (layout regression risk, out of scope). Changing the headline or link prefix now (out of scope). | stage-25-resume-renderer | 2026-12-13 |
| D2 | A | Skill group order: (1) stored `source_category` when it is in the group set, (2) category via the category hints, (3) the normalised name map, (4) `Other`. A category counts only when it maps to a non-Other group. | The name map used to run first and ignored the stored category when the name was known. An unmapped category such as `Misc` would send SQL tools to `Other`. | No SQL tool in `Other`; the stored category is respected. | Category-only (uncategorised data lands in `Other`). Name-first (ignores stored intent). | stage-25-resume-renderer | 2026-12-13 |
| D3 | A | Fallback name map (normalised keys): Databases (sql, t-sql, sql server, sqlite, ssis, ssms, mysql, mongodb, postgresql); Testing (xunit, mstest, nunit, tdd, pytest); Backend & APIs (.net, .net core, asp.net core, entity framework); Frontend (html, html5, css, css3, react, angular, vue, vue.js); Cloud & DevOps (git, github, github actions, ci/cd, azure, azure app service, docker); Data & BI, a new group before `Other` (tableau, excel, power bi). Existing `_SKILL_GROUPS` entries not listed keep their mapping. | The ticket's list must map to non-Other groups. Tableau and Excel fit none of the existing headings. "javascript frameworks" is read as react, angular and vue. | Grouped Skills lines on a BI posting match the gold structure. | Tableau and Excel under `Other` (violates scope 1). Tableau and Excel under Databases (misleading; kept only as a fallback). Renaming existing groups (breaks an existing pin). | stage-25-resume-renderer | 2026-12-13 |
| D4 | A | `is_status_only_highlight` is true only when the text, minus a leading qualifier (currently, enrolled in, completed) and trailing date or term tokens, has at most 12 words, contains a status keyword (co-op, coop, internship, intern, work term, work-integrated learning, enrolled or enrolment, program), and contains no digit metric or action verb from a fixed list (built, developed, led, reduced and similar). It applies at fact selection and to writer bullets at render time, in the tailoring domain. | Extraction moves prose `employment_type` into highlights. Filtering at tailoring keeps the change in scope. A conservative rule avoids dropping real achievements. | No co-op status bullet; the writer's facts no longer spend tokens on status lines. | Filtering in extraction (a data repair for stage 26). Reusing `is_prose_employment_type` (different semantics). Asking the model (adds a call). | stage-25-resume-renderer | 2026-12-13 |
| D5 | A | `employment_tag` maps a co-op or coop employment type to `Co-op` and an intern type to `Internship`, otherwise None. The tag is appended as ` (Tag)` unless the title already contains it, case-insensitively. | The status stays visible once, in the title. | The status appears once, not as a bullet. | A raw `employment_type` (leaks prose). A separate line (noise). | stage-25-resume-renderer | 2026-12-13 |
| D6 | A | `format_place`: Remote gives `Remote`; city and region give `City, Region`; city and country give `City, Country` (country printed as stored, no ISO expansion); city alone gives `City`; otherwise None. It serves both the header and positions. | Region-less positions lost their country (F32). | `Toronto, ON` and `Warsaw, Poland` as the desired output. | An ISO-code expansion table (data repair for stage 26). Always printing the country (contradicts the `City, Region` structure). | stage-25-resume-renderer | 2026-12-13 |
| D7 | A | Certification line `Name — Issuer, Date: description`. Absent parts are omitted, the description is whitespace-collapsed and not truncated, and there is no trailing colon. | Stored descriptions were never rendered (F26). | Certifications carry their stored descriptions. | Truncating descriptions (a fact-budget concern, F28, out of scope). | stage-25-resume-renderer | 2026-12-13 |
| D8 | A | `## Languages` is its own section after Education, joined with ` · `, and omitted when empty. The programming-language Skills group keeps its name `Languages`. | Languages sat inside Education (F27). The section heading and the `Languages:` skill line are distinct strings. | A separate Languages section without changes to existing assertions beyond the one allowed. | Renaming the skill group to `Programming Languages` (breaks an existing pin). | stage-25-resume-renderer | 2026-12-13 |
| D9 | A | `RESUME_RENDERER_VERSION = "resume-render-v2"` lives in the domain (`tailoring/domain/documents.py`), is imported into `tailoring/application/service.py`, and is concatenated into the digest prefix. `_DIGEST_VERSION` and `TAILORING_VERSION` are unchanged. `docs/prompts.md` documents bumping it on any `render_resume` output change. | Renderer-only changes shipped stale cached documents (F45). An existing pin requires `_DIGEST_VERSION == TAILORING_VERSION`, so the renderer version cannot be carried in that value. | A renderer change regenerates cached documents; the prompt version does not change. | Bumping `_DIGEST_VERSION` (breaks the pin and mixes prompt and renderer). Hashing the renderer source (non-deterministic across refactors, invisible to reviewers). | stage-25-resume-renderer | 2026-12-13 |
| D10 | A | The allowed test edit applies to `tests/unit/tailoring/test_tailoring_evidence.py`, one assertion only (the `Languages: English (native)` assertion). | The ticket cites a stale path. The owner approval covers that one assertion. | Languages lands without other test edits. | Leaving the test red. Editing other assertions. | stage-25-resume-renderer | 2026-12-13 |
| D11 | A | `render_resume_pdf` is unchanged unless a test shows `## Languages` is not rendered as a generic section. | The PDF writer parses `##` headings generically. | PDF parity with `resume.txt`. | Pre-emptive PDF layout work (out of scope). | stage-25-resume-renderer | 2026-12-13 |
| D12 | A | No new trace events or reason codes. | No new model calls; the existing writer trace already records `tailoring-draft-v3`. | Zero personal data added to traces; zero added cost. | A `cache_miss.renderer_version` reason (needs the old version stored, which is a schema change). | stage-25-resume-renderer | 2026-12-13 |

