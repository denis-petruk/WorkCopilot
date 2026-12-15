# Product Definition — Normative Behavior

> **Scope / Area:** Product capabilities, Stages 1–4 intake, skill intelligence, job search & `JobPreferences`, job requirements extraction, approved target behavior for later stages, and non-goals.
> **Product Stage:** Stages 1–4 (`Resume Intake & Candidate` v3, `Skill Catalog & Qualification Resolution`, `Job Search & JobPreferences`, and `Job Requirements Extraction`).
> **Claim Status:** `implemented/exists` for Stages 1–4 v3 intake, SQLite storage, review, `SkillCatalog`, pure qualification resolver (`skills/domain/resolver.py`), `JobPreferences`, `JobSpyAdapter`, `OD-25` dedupe, terminal exclusion, and structured job-requirements extraction; `approved target` for later stages (`5`–`8`).
> **Owner:** `product maintainer`
> **Applicable Decision & Acceptance IDs:** `A01`, `A05`–`A17`, `D17`, `D22`, `EF-AC01`, `EF-AC08`, `RI-D01`–`RI-D15`, `AC01`, `AC06`–`AC26`, `AC36`–`AC40`, `OD-09`–`OD-13`, `OD-34`
> **Current Links:** [architecture.md](./architecture.md) · [decisions.md](./decisions.md) · [acceptance-matrix.md](./acceptance-matrix.md) · [workflow.md](./workflow.md) · [security.md](./security.md) · [persistence.md](./persistence.md) · [source-notes.md](./source-notes.md)

---

## 1. Active State vs Approved Target

| Capability | Status in Active Checkout (`job_automation/`) | Claim Status | Target Stage |
|---|---|---|---|
| Structured extraction with `LLMResumeParser` v11 and `validate_and_normalize_extraction` / `map_extracted_resume_indexed` | Wire DTOs (plain section-local skills, no `is_current`) validate and map to `Candidate` (`schema_version = 3`, 6-field `Location`, flat `interests`, `highlights`, Python-derived `is_current`) after URL-safe privacy filtering | `implemented/exists` | Stage 1 |
| Intake & skill CLI | `python -m job_automation` supports `upfront`, `ingest`, `review`, `gaps`, `confirm`, `status`, `resolve-skill`, `catalog-list`, and `enrich-skills` | `implemented/exists` | Stages 1–2 |
| Master résumé ingestion, local DOB collection, deterministic `v1 -> v2 -> v3` upgrade, merge/CAS, and user review/edit/confirm | Native SQLite stores structured facts (`schema_version = 3`) and private files retain originals | `implemented/exists` | Stage 1 |
| Skill catalog, DAG relations, bounded `ChatOllama` relation proposer (`enrich-skills`), and pure qualification resolver (`skills/domain/resolver.py`) | Persistent SQLite `SkillCatalog` (`0002`), cycle/unknown filtering outside resolver, and deterministic interval-union resolution with `0` DB/LLM calls and zero missing-skill interrogation | `implemented/exists` | Stage 2 |
| `JobPreferences`, `JobSpyAdapter`, `OD-25` deduplication & terminal exclusion | Separate `JobPreferences` (`Candidate` 1:N, CAS, `RI-D05` isolation), grouped `JobSpy` 1.5.0 child runner with hard-PII guard & HTML sanitization, Design v5 Option B scope/keyword filters, `OD-25` Indeed-canonical dedupe, salary-cohort ordering, and permanent `APPLIED`/`SKIPPED` exclusion prior to LLM calls | `implemented/exists` | Stage 3 |
| Structured job extraction & durable checkpoints | `job-model-extract-v7` via `LLMPort`/`ChatOllama` (one slim call over numbered JD lines, untrusted-JD delimiters, metadata-only traces); qualification lines and duties are filled by code from the numbered lines, not written by the model; the model adds only verified unlabeled lines, non-skill requirements with their alternatives, and preferred lines; SQLite `0003` chunked checkpoints and `resume-search` | `implemented/exists` | Stage 4 |
| Job search CLI | `python -m job_automation` supports `profile`, `gaps`, `extract`, `tailor`, `run`, `document-review`, `final-review`, `preferences-create`, `preferences-replace`, `preferences-show`, `preferences-list`, `search`, `resume-search`, and `results`; there is no standalone resolve subcommand | `implemented/exists` | Stages 3–4 |
| Compatibility scoring & ranking | `match_job` hard checks with required professional groups (`any_of` counts once), strict overall years with degree/years alternatives, and degree ladder reported as statuses (A09-S11, `jobs/domain/policies.py`); batch ranking by W3 (required group coverage, then preferred, then met required groups, then batch order) (delivery stages 02, 21, 28); known gaps in the run-1 audit | `implemented/exists` (defects open) | Stage 5 |
| Grounded one-page PDF résumé + Cover Letter tailoring | `tailoring-draft-v4`, fact-cited bullets, claim checker, one-page PDF (delivery stages 03, 19–21); quality defects in the run-1 audit | `implemented/exists` (defects open) | Stage 6 |
| Form filling, accounts, CAPTCHA pause, final review, parked-job resolution | In-process Patchright form stage, Keychain credentials, email codes via MCP mail (primary) with IMAP fallback, human CAPTCHA pause, final review on by default, `resolve` (delivery stages 04, 05, 09, 22) | `implemented/exists` (custom dropdowns supported (R2-F15 fixed, stage 33); automatic login and email-code sign-in implemented (R2-F9 fixed, stage 36); browser errors before submit are recorded as `failed` with a code-only reason and stop the run, R2-F8 fixed in fix-r2; see [known-issues.md](./known-issues.md)) | Stage 7 |
| Separate browser worker(s), `BlockerPolicy` / `SubmissionGate` as named components, Notion MCP | **Absent** | `approved target` | Stage 7 |
| FastAPI REST/SSE API, `EventBus`, `RunManager` | **Absent** | **Possible improvement, not planned** (owner decision 2026-12-12) | — |
| Installed `job-agent` CLI | **Absent** | Later target | After terminal delivery |
| LangGraph run graph | Single LangGraph state graph for `run` with interrupts (CAPTCHA, document review, final review, resolve), `SqliteSaver` resume (`run --resume`), migration `0006` outcomes/submit ledger, and `RUN_MAX_POSTINGS` cap (default 3, max 5) | `implemented/exists` | Delivery stage 31 |
| Desktop shell (React/TypeScript/Electron) | **Absent** | **Possible improvement, not planned** (owner decision 2026-12-12) | — |

Stage 1 evidence is recorded in the Stage 1 verification record, Stage 1–2 evidence in the Stage 1–2 verification record, regression fix evidence in the nested-schema verification record, and Stages 3–4 evidence in the Stages 3–4 verification record (these historical records are not part of this repository; see [source-notes.md](./source-notes.md)). Delivery stages 01–22 and 24–31 (plus the 31b `RUN_MAX_POSTINGS` cap, PR #42) are merged. Open: the owner operator checks and the stage 23 live prompt sweep. Historical architecture stage numbers in the table are not delivery order.

---

## Why it is built this way: local model, truthful documents, Responsible AI

This project automates a sensitive task: speaking for a real person to real employers. The design choices below follow from one rule: the tool may save the candidate time, but it may never misrepresent the candidate, leak their data, or take a decision they cannot see and overrule.

**Local model by default.** A résumé, work history, work-authorization status and contact details are personal data. Every model call runs on a local Ollama model behind a single `LLMPort`, one call at a time. Nothing about the candidate is sent to a cloud model provider; the only outbound data is what the candidate chooses to submit to an employer. A local model also means no per-token cost, offline operation and reproducible benchmark runs against a pinned model.

**Python decides; the model only reads and writes text.** Eligibility, skill coverage, ranking, routing, form actions and the submit gate are deterministic code with unit tests and offline benchmarks. The model extracts structure from text and drafts prose, and its output is validated against a schema before use. Every decision can therefore be explained, reproduced and tested. This holds outside Auth+Form; see `decisions.md` §17 for the bounded tool-calling amendment there.

**Truthful documents.** Tailoring means choosing and phrasing the candidate's real evidence for a posting, never inventing it. Python renders employers, titles, dates, education and contacts from confirmed facts. Each résumé bullet must cite a confirmed fact, and claims the profile does not support (tools, numbers, finished credentials that are only expected) are flagged or removed. The candidate reviews the documents and approves the final submission.

**A deliberate training ground for LangChain and context management.** Part of the project's purpose is to practise two engineering skills on a real problem, which explains several constraints that may look unusual:
- **LangChain on a small local model.** LangChain is used for `langchain-ollama` `ChatOllama(...).with_structured_output(json_schema)` behind one `LLMPort` for every model call, and `ChatPromptTemplate` + `FewShotChatMessagePromptTemplate` in `job-model-extract-v7`. The rule (A25) is LangChain-first: wherever a LangChain/LangGraph building block fits (prompt templates, structured output/parsers, retries/fallbacks, text splitters, graphs, interrupts, checkpointers) it replaces hand-written code, ticket by ticket, so remaining prompts move to LangChain templates in the ticket that touches them. Stage 31 (`stage-31-langgraph-run`) runs the whole `run` as one LangGraph state graph (interrupts for CAPTCHA, document review, final submit and resolve; `SqliteSaver` checkpointer for `run --resume`), with Python deciding every route and intake staying outside the graph.
- **Context management as a first-class constraint.** The context window is treated as a budget. Job descriptions are split into labelled chunks (requirements, responsibilities, skills, company, unlabeled) and only the useful chunks reach the model. Each prompt has explicit character caps and an output-token budget. Writer input is a ranked brief of numbered facts rather than raw text, with one model call per posting. Over-size input fails closed (`LLMContextOverflow`) instead of being silently truncated, and traces record prompt and completion tokens per call. The chunking rationale is in [architecture.md](./architecture.md#7-job-extraction-context-shaping).

The trade-off is visible and measured. The run-1 audit showed that some caps were set too tight (the writer lost the job's duties and the most relevant facts), and stages 27 and 29 re-tuned them against benchmarks rather than abandoning the approach.

**Responsible AI as the reference frame.** The project is built with the AWS Responsible AI dimensions as its reference frame. Each dimension is mapped to a concrete control in this codebase:

| Dimension | How this project applies it |
|---|---|
| Fairness | The same deterministic rules score every posting. The tool never pads a résumé with posting keywords the candidate lacks, so it does not game employers' screening. Legal, EEO, consent and ID fields never reach the model and are never auto-answered. |
| Explainability | Every skip or match carries a reason code and coverage; each run writes per-posting `job.json`, `match.json` and a `report.json`. |
| Privacy and security | Local inference; hard PII is scrubbed before extraction; contacts never enter model prompts; credentials live only in the macOS Keychain; traces hold metadata only; tests use synthetic data only. |
| Safety | Posting text is wrapped as untrusted input and instructions inside it are ignored. CAPTCHAs pause for a human and are never solved automatically. No submission happens without the final review. |
| Controllability | Document review, a revision cap of 3, final review on by default, and a per-run cap on tailored postings (`RUN_MAX_POSTINGS`, default 3, at most 5) keep the candidate in charge. |
| Veracity and robustness | Fact-cited bullets, a claim checker, schema validation with at most one repair, and held-out benchmark sets that are kept apart from tuning data. |
| Governance | A decision register, versioned prompts, a changelog for every change, test-first development and an independent review gate before merge. |
| Transparency | The repository documents how the pipeline works, which prompts it uses and its known defects; generated documents can be inspected before anything is sent. |

These controls are measured as well as claimed. The run-1 audit found where they fall short: a project misattributed to an employer passed every check, and a letter admitted a gap it should not have. Stages 24–31 addressed those findings; remaining open items and owner operator checks are tracked in [known-issues.md](./known-issues.md).

---

## 2. Scope (`Approved Target`)

One local adult user, one active `Candidate` aggregate, one running search session at a time (approved terminal target). Terminal only; a Python FastAPI backend and a desktop shell are only possible improvements (not planned, owner decision 2026-12-12); no cloud service or multi-tenant registration. Runtime LLM is local Ollama by default (`implemented/exists` via `OllamaLLMAdapter`).

---

## 3. Candidate Lifecycle (`RI-D01`–`RI-D15` and Later Scope)

- **Hybrid Master Résumé & Review (`RI-D01`, `RI-D14`, `RI-D15` — Stage 1):**
  - The master résumé is the canonical input baseline and is never overwritten by tailored files.
  - Re-extraction merges into existing `Candidate` by stable identities, preserving historical facts, confirmed answers, `schema_version`, and `revision`; omitted/generated defaults never erase confirmed facts (`AC06`, `AC08`). Ambiguous merge conflicts surface for human review.
  - Initial user review, edit, and explicit confirmation (`RI-D15`) are mandatory before `Candidate` reaches `ready`.
- **Aggregate & Entities (`RI-D02`, `RI-D03`, `RI-D09`, `RI-D10` — Stage 1):**
  - `Candidate` Aggregate Root includes `PersonalInfo` and `ApplicationProfile` (`RI-D02`); `JobPreferences` is a separate aggregate with `Candidate 1:N` (`RI-D03`, contract detailed in Stage 3).
  - `Employment` owns `Position` (`RI-D06`); `Project` is a separate entity (`RI-D09`). Under historical **`RI-D10` (scoped supersession of `AC07`/`A05`)**, Stage 1 stored accomplishments nested inside `Position` and `Project`; under the owner-accepted **2026-12-06 `schema_version = 2` scoped amendment**, `Position` and `Project` store ordered **`highlights: list[str]`** replacing separate `responsibilities` and `NestedAchievement`/`Outcome`, while a standalone `Achievement` entity remains **excluded**.
  - In v3, projects are undated and not linked to a position; position location is `"remote"`, a structured `Location`, or absent. Unparseable location text becomes a non-blocking review gap. Project skills prove presence without asserting years of experience.
  - Education, credentials, languages, and structured links are typed (`RI-D13`). `CandidateSkill` carries 4-way refs (`position_ids`, `project_ids`, `education_ids`, `credential_ids`) and no proficiency field (`RI-D11`).
- **Contacts, Hard PII & Legal Facts (`RI-D04`, `RI-D05` — Stage 1):**
  - Local country wins when present; otherwise extraction may supply a recognized country, with conflicting values surfaced for review. Contacts and address stay local; DOB is collected upfront **outside LLM** alongside all hard PII. Unknown facts ask the human; search-time work authorization assumptions never become confirmed legal application answers.
- **Interests & Skill Questions (`A05`, `A06` — `approved target`):**
  - Update Interests separately (`target title`, `seniority`, `goals`, `location`), invalidating affected search/match results.
  - Never interrogate the user about missing job skills (`A06`); record gaps instead. Confirmed reusable profile answers update `Candidate`; job-specific answers stay scoped to that application. Zero fabricated facts.

---

## 4. Discovery and Matching (Historical Stages 3–4 Implemented; Terminal Target Pending)

1. **Implemented Stages 3–4 discovery, deduplication, pre-LLM filtering & requirements extraction:**
   - `JobSpyAdapter` runs grouped `JobSpy` 1.5.0 lookups (`indeed`, `linkedin`) with hard-PII blocking, HTML-to-plain-text sanitization, and strict board URL validation. Under Design v5 Option B, a `hybrid` scope admits `hybrid | onsite` postings matching the selected city, region, and country (`remote` stays strict and `work_mode=None` stays rejected); because JobSpy 1.5.0 exposes only `is_remote`, `JobSpyAdapter` projects `is_remote=False` as `"onsite"` (non-remote).
   - `OD-25` deduplication resolves exact source keys first, then unambiguous cross-provider matches using normalized `(company, title, location)`; it prefers Indeed as canonical link/anchor, retains alternate aliases, and preserves distinct Indeed IDs without arbitrary collapse. Permanent `APPLIED`/`SKIPPED` terminal exclusion runs strictly before LLM requirements extraction (`A08`).
   - Title expansion was removed as dead code (2026-12-12); only the stored `expand_titles` preference flag remains in saved payloads.
   - Approved Design v3–v5 supersession for Stages 3–4: salary is treated as employer metadata used only to order the preparation queue within comparable `(currency, period)` cohorts (without currency conversion or compensation filtering), and per-run posting/extraction caps were removed in favor of bounded per-record/per-call safety limits (`128 KiB` storage bound, `12,000` char / `1,500` output-token model bound).
   - Job extraction (`job-model-extract-v7`) returns skills, years, non-skill requirements and verified unlabeled lines from numbered JD lines; code fills `requirements` and `duties` from the headed lines, with zero `Candidate` mutation. Previously extracted requirements are reused when the description text, hash, sanitizer version, prompt version, and model contract match; a new search still performs discovery.

## Target delivery

See the [approved terminal workflow](./workflow.md). Establish the [extraction baseline](./testing-benchmarks.md) first. The subsequent target excludes LinkedIn sources and destinations, identifies postings by employer URL or employer and requisition ID, and routes one posting at a time. Matching scores flat required-skill coverage (A09-S11, `jobs/domain/policies.py` `match_job`), superseding the earlier weights (required 2, preferred 1) and the 50/60 close-match band; weights are revisited in ticket 28. Later delivery covers document review, account handling, submission, resolution and recommendations.
