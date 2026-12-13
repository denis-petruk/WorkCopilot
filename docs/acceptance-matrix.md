# Approved Decision to Implementation and Verification Matrix

> **Scope / Area:** Normative acceptance obligations — Engineering Foundation Stage 0 (`EF-AC01`–`EF-AC13`), Product Target (`AC01`–`AC49`), Scoped Stage 1–2 Supersession (`AC07`/`A05` for `RI-D10`), and Deferred Obligations (`LEGACY-D01`, `LEGACY-D02`)
> **Product Stage:** Stages 1–4 (`Resume Intake & Candidate` v2, `Skill Catalog & Qualification Resolution`, `Job Search & JobPreferences`, and `Job Requirements Extraction`); the broader obligations span Stages 1–8.
> **Claim Status:** Foundation evidence comes from Stage 0 receipts; Stage 1 intake evidence is recorded in Stage 1 verification (not carried into this repository); Stage 1–2 v2 Candidate & Skill Intelligence evidence (`AC06`–`AC08`, `AC10`–`AC12`, `EX-01`–`EX-10`) is recorded in Stage 1–2 verification (not carried into this repository); regression evidence is in nested-schema verification (not carried into this repository); Stages 3–4 evidence (`AC02`, `AC04`, `AC09`, `AC13`–`AC15`, `JS-01`: `AC30`, `AC43`, `AC47`, `AC48`) is recorded in Stages 3–4 verification (not carried into this repository) (see finalization receipt (not carried into this repository) for local `` commit SHA and closure status). Later product obligations (Stage 5 ranking/matching and Stages 6–8) and deferred cases retain their existing statuses.
> **Owner:** `acceptance maintainer`
> **Applicable Decision & Acceptance IDs:** `EF-AC01`–`EF-AC13`, `D16`–`D26`, `AC01`–`AC49`, `A01`–`A24`, `RI-D01`–`RI-D15`, `AC07`, `A05`, `AC06`, `AC08`, `AC11`, `JS-01`, `LEGACY-D01`, `LEGACY-D02`
> **Current Links:** [decisions.md](./decisions.md) · [architecture.md](./architecture.md) · [product.md](./product.md) · [workflow.md](./workflow.md) · [testing-benchmarks.md](./testing-benchmarks.md) · Design (not carried into this repository) · Plan (not carried into this repository) · Implementation Receipt (not carried into this repository)

---

## 1. How to Use

- Acceptance criteria are **verification contracts**, never claims that code exists or tests pass.
- **Stage 0 (`EF-AC01`–`EF-AC13`)** and **Product Target (`AC01`–`AC49`)** are maintained in **separate tables**; do not mix Stage 0 governance criteria with legacy/product `ACxx` rows.
- Proposed items (`P01`–`P08`) and deferred items (`LEGACY-D01`, `LEGACY-D02`) are never silently promoted to `A`.
- Traceable receipts (commands, exit codes, `path:line`, independent G4/G5 verdicts) establish completion.

---

## 2. Engineering Foundation Acceptance Criteria (`EF-AC01`–`EF-AC13` — Stage 0)

_Superseded; original not carried into this repository._

## 3. Scoped Supersession: `AC07` / `A05` for Stages 1–2 (`RI-D10`)
See [decisions.md#4](decisions.md) (Scoped Supersession Cross-Reference).

## 4. Product Acceptance Obligations (`AC01`–`AC49` — Approved Target, Stages 1–8)

*The product obligations below span Stages 1–8. Stage 1 evidence for `AC06`–`AC08` is listed in the Stage 1 plan coverage matrix (not carried into this repository) and Stage 1 verification (not carried into this repository). Stage 1–2 evidence for `AC06`–`AC08`, `AC10`–`AC12`, and `EX-01`–`EX-10` is listed in the Stage 1–2 plan (not carried into this repository) and Stage 1–2 verification (not carried into this repository). Stages 3–4 evidence for `AC02`, `AC04`, `AC09`, `AC13`–`AC15`, and `JS-01` (`AC30`, `AC43`, `AC47`, `AC48`) is listed in the Stages 3–4 plan (not carried into this repository) and Stages 3–4 verification (not carried into this repository) (with Stage 5 matching and compatibility ranking portions of `AC09` and `AC13`–`AC15` remaining Stage 5 scope). Later and cross-stage obligations require their own evidence.*

| Case | Decision | Required Observable Behavior / Verification (`Approved Target`) | Target Stage |
|---|---|---|---|
| `AC01` | `A01` | Single active `Candidate`; local app requires no multi-user signup/cloud backend; synthetic startup smoke. | Stage 1, 8 |
| `AC02` | `A02` | Import-boundary tests reject domain SQL/LLM/browser (Patchright)/LangGraph and concrete adapters in use cases; cross-module contracts only; no cycles. | Stage 1–8 |
| `AC03` | `A03` | Verify declared stack against real manifests and entry points; isolated Electron shell with local backend; local Ollama default. | Stage 1, 8 |
| `AC04` | `A04` | One `sqlite3` DB with migrations, WAL, foreign keys, parameterized SQL, short transactions; no ORM/checkpoint DB. | Stage 1–3 |
| `AC05` | `A04` | Documents/logs live outside checkout; `artifact_id`s resolve canonical private paths only; traversal/symlinks rejected. | Stage 1, 6, 8 |
| `AC06` | `A05`, `RI-D14`, `RI-D15` | Re-extract revised master résumé then merge by stable IDs (`RI-D14`); preserve confirmed history/answers; mandatory initial review/confirm (`RI-D15`). | Stage 1 |
| `AC07` | `A05`, `RI-D09`, `RI-D10` | `Employment` owns `Position`; separate `Project`; **scoped supersession (`RI-D10`): nested accomplishments inside `Position` and `Project` (ordered `highlights: list[str]` in `schema_version = 2` under the 2026-12-06 amendment, superseding Stage 1 separate `responsibilities` + `NestedAchievement`/`Outcome`), no standalone `Achievement`** *(historical rationale preserved in §3)*; typed education/credentials/links. | Stage 1 |
| `AC08` | `A05`, `OD-01`–`05`, `RI-D14` | `revision`/CAS preserves concurrent facts; established identity uses latest explicit fields, omissions/defaults preserve facts, ambiguous entities defer without blocking others; `schema_version`/migration tested. | Stage 1 |
| `AC09` | `A05` | Updating Interests replaces prior interests, invalidates affected search/matches, retains terminal history, uses target/location/seniority. | Stage 1, 3, 5 |
| `AC10` | `A06` | Industry-neutral catalog; aliases canonicalized, default ML abbreviation; validated relation proposal only; no invalid cycles. | Stage 2 |
| `AC11` | `A06`, `OD-09`–`13`, `OD-34` | Inheritance proves presence, not invented years; relevant dated direct/child intervals union without overlap; conservative undated lower bounds. | Stage 2, 5 |
| `AC12` | `A06`, `OD-19`, `OD-31` | Pure deterministic resolver. If no qualifications are scorable, check employer text once and skip if still empty. | Stage 2, 5 |
| `AC13` | `A07` | Process each unseen posting through extraction and routing before taking another. | Stage 3–5 |
| `AC14` | `A07` | Expand only the title on exhaustion. Retry once if expansion yields no unseen postings. Status: code exists (expansion port is stored by the service) but the run never calls it. | Stage 3, 5 |
| `AC15` | `A08`, `OD-25` | Use employer URL without tracking parameters or employer and requisition ID. Different requisition IDs remain distinct. | Stage 3–5 |
| `AC16` | `A09`, `OD-06`, `OD-09`–`10`, `OD-16`–`17` | Separate hard eligibility from scored professional gaps. Unknown foreign-country eligibility at 60% or above parks before tailoring; for a close match, ask at run end for profile enrichment without changing its route. | Stage 5 |
| `AC17` | `A09`, `OD-17`–`20`, `OD-32`–`33` | Full precision: below 50% drops, 50% to below 60% stays a close match, at least 60% with hard eligibility met advances. | Stage 5 |
| `AC18` | `A09`, `OD-07`–`15`, `OD-21`, `OD-30`–`34` | Deduplicate qualifications. Required weighs 2, preferred or unstated priority weighs 1. Award points for confirmed supporting evidence. | Stage 5 |
| `AC19` | `A10` | One initial LLM request yields summary, adapted bullets/skills, and Cover Letter; no regenerated/mutated `Candidate`. | Stage 6 |
| `AC20` | `A10` | Use confirmed evidence and evaluate fabricated facts in the benchmark. A factuality flag alone does not block upload or trigger repair. | Stage 6 |
| `AC21` | `A10` | Render one-page ATS-readable PDF résumé and Cover Letter even if optional; extraction roundtrip verifies PDF; renderer never reinserts unselected evidence. | Stage 6 |
| `AC22` | `A11` | One posting executes at a time with one serialized model gateway. | Stage 7, 8 |
| `AC23` | `A11` | Batch eligible fields for one page. At run end collect questions for selected parked postings. | Stage 7, 8 |
| `AC24` | `A11` | Parking and skipping release the active job. CAPTCHA, mailbox authorization and enabled reviews freeze the run. | Stage 7 |
| `AC25` | `A11` | Answers immediately update the candidate profile within the applicable scope. | Stage 7 |
| `AC26` | `A11` | No submission quota. End finishes the active posting and enters issue resolution. | Stage 7 |
| `AC27` | `A12` | One run graph (`A12-R24`; replaces the original two-graph `TailoringGraph`/`ApplicationGraph` spec); unique `thread_id`; persisted LangGraph checkpointer (`SqliteSaver` in private `run-state.db`, replacing the original `InMemorySaver`, no-checkpoint-DB spec). **Status: target, ticket `stage-31-langgraph-run` (D1; supersedes this row: one graph for the whole `run`, `SqliteSaver` checkpointer in private run-state.db). Not in code today.** | Stage 6–8 |
| `AC28` | `A12` | Native `interrupt`/`resume` and conditional loops; bounded retries, minimal typed state IDs/revisions, no secrets/browser handles, idempotent node replay. **Status: target, ticket `stage-31-langgraph-run` (D1; interrupts for CAPTCHA/document review/final submit, parked/applied/failed statuses; Python decides routes).** | Stage 6–8 |
| `AC29` | `A12`, `OD-35` | Deterministic known fields + allowlisted bounded fallback; tools/indirect paths cannot bypass `SubmissionGate`. | Stage 7 |
| `AC30` | `A13` | Shared `LLMPort` (`shared/llm.py:133`) + `OllamaLLMAdapter` (`infrastructure/llm/ollama.py:53`) exist; no separate Gateway/Queue type (`SerializedLLMPort` in `infrastructure/locking/local_lock.py` serializes calls); schema validation, bounded retry, context cap; one model call at a time, `Application > Tailoring > Analyzer`. | Stage 7–8 |
| `AC31` | `A13` | Gateway has no business rules; fake adapter proves provider substitution and cancellation. | Stage 0, 8 |
| `AC32` | `A14` | Central pure `BlockerPolicy` routes `CONTINUE`/`RETRY`/`ASK_USER`/`SKIP_JOB`/`REQUIRE_APPROVAL`. | Stage 7 |
| `AC33` | `A14` | Mailbox verification and password recovery are scoped to the current account. Sign-in MFA skips for the run, including email MFA. | Stage 7 |
| `AC34` | `A14` | No inferred protected traits or legal claims; country-scoped work auth/sponsorship; hard PII (`DOB`, SSN, criminal, etc.) never sent to LLM; use explicit scoped facts privately where permitted and park missing required facts. | Stage 1, 7 |
| `AC35` | `A14` | Payment/identity verification/mandatory video interview skip; user performs formal assessment/scheduling; CAPTCHA interrupts for human verification in current scope (`2026-12-01`). | Stage 7 |
| `AC36` | `A15` | Independent document and final review. Document revision affects flagged documents only. Final changes return to form filling. | Stage 6–8 |
| `AC37` | `A15`, `OD-35`, `OD-41`, `OD-44` | Final review defaults on; “Yes, submit” authorizes one click for the reviewed posting. Turning review off persists automatic authorization and announces it at search start; turning it on immediately revokes automatic authorization. The deterministic fail-closed `SubmissionGate` checks current authorization at dispatch; LLM cannot activate/bypass it; independent G4/G5 required. | Stage 7–8 |
| `AC38` | `A16` | Record stage and reason for skips. Unselected parked jobs, MFA and unresolvable required fields are run-only skips. | Stage 7 |
| `AC39` | `A17` | Recommend up to three projects and three certifications for applied and close matches, prioritizing shared gaps and naming the postings. | Stage 8 |
| `AC40` | `A17` | Optional Notion MCP logs confirmed `APPLIED` only; disabled = 0 calls; Notion error never undoes `APPLIED`. **Status: possible improvement, not planned (D3).** | Stage 8 |
| `AC41` | `A18` | REST typed commands + SSE, backend authoritative; events emitted after commit; bounded in-process `EventBus`. **Status: possible improvement, not planned (D3).** | Stage 8 |
| `AC42` | `A18` | Authorized ack <= produced cursor; duplicate ack/replay safe; `7→9` gap gets authoritative snapshot; disconnect != cancel. **Status: possible improvement, not planned (D3).** | Stage 8 |
| `AC43` | `A19` | Single `entrypoints/bootstrap.py` constructs injected dependencies; no `BaseRepository`, service locator, global side-effectful init, or DI framework. | Stage 1–8 |
| `AC44` | `A20` | Retry safe transient failures within bounds; persist the submit attempt before dispatch, count only confirmed applications and never replay a click. Dedicated uncertain-outcome recovery is outside this version. | Stage 7 |
| `AC45` | `A20` | Restart preserves terminal history and unresolved attempts, not volatile graph/browser state. | Stage 7–8 |
| `AC46` | `A21`, `OD-28`–`29` | Production Keychain namespace `job-automation.credentials.<site>`; SQLite holds refs only; secret-free errors; no bulk delete. | Stage 7 |
| `AC47` | `A22` | `AppSettings` centralizes policy limits; invalid values raise `ConfigurationError`; no secrets in defaults. | Stage 0, 8 |
| `AC48` | `A23` | Four test levels; five-gate receipts; frontend checks when applicable; no live submissions or live model in default tests. | All |
| `AC49` | `A24` | Lightweight native redacted logs with run/job context; bounded rotation; no standalone monitoring platform or raw prompt PII. | Stage 8 |

---

## 5. Deferred Acceptance Obligations (`LEGACY-D01`, `LEGACY-D02`)
See [decisions.md#2](decisions.md) (`LEGACY-D01`, `LEGACY-D02`).

## 6. Historical Overlay Notes (`2026-11-30`)

_Superseded; original not carried into this repository._

