# Approved decision to implementation and verification matrix

**Status:** normative acceptance obligations derived from A01–A24 in `decision-register.md`. The phase numbers refer to the proposed migration sequence and must be updated after the actual checkout design/plan gates. These are test specifications, not claims of implemented functionality or passing tests. Proposed decisions P01–P08 are not silently approved. Tests are synthetic/offline; actual model runs belong to the deferred benchmark dataset.

## How to use
- Research maps each applicable ID to actual source and existing tests; label `PRESENT`, `PARTIAL`, `MISSING`, or `UNKNOWN`, with evidence.
- Design specifies the implementation contract for each applicable ID; record conflicts, migration bridges and unresolved P items. Do not invent behavior to close a gap.
- Plan assigns each ID to at least one phase, exact code/test paths, and acceptance evidence. Each phase lists relevant IDs only.
- Phase coder produces runnable tests or review evidence. Reviewers verify the actual diff and report `PASS`, `FAIL`, `BLOCKED`, or `NOT_APPLICABLE` (with reason). `NOT_APPLICABLE` is not allowed for an approved requirement assigned to the phase.
- Final review accounts for every approved ID and every applicable case below. A deferred item must be explicitly authorized; a missing approved requirement cannot be silently deferred. Traceable receipts, not document existence, establish completion.

| Case | Decision | Required observable behavior / verification | Phase (proposed) |
|---|---|---|---|
| AC01 | A01 | Single active Candidate; local app does not require multi-user signup/cloud backend; synthetic startup smoke. | 1, 2, 3, 8, 9 |
| AC02 | A02 | Import-boundary tests reject domain SQL/LLM/Playwright/LangGraph and concrete adapters in use cases; cross-module contracts only; no cyclic module imports. | 1, 2, 3, 8, 9 |
| AC03 | A03 | Verify declared stack against real manifests and entry points; Electron isolated shell works with existing backend; local model default. | 1, 4, 8, 9 |
| AC04 | A04 | One sqlite3 DB with migrations, WAL, foreign keys, parameterized statements and short transactions; no ORM/checkpoint DB. Temp DB migration idempotence and rollback tests. | 3 |
| AC05 | A04 | Documents and logs are files outside checkout; artifact IDs resolve only approved canonical paths; traversal rejected. | 3, 6, 8 |
| AC06 | A05 | Re-extract revised master then merge stable IDs; preserve existing projects, achievements, position history, reusable answers; no duplicate accomplishment or overwritten master. | 2, 3 |
| AC07 | A05 | Employment owns Positions; direct Project/Achievement collections with optional links; one canonical achievement even if linked to both; typed education/credentials/links. | 2 |
| AC08 | A05 | Concurrent reusable profile updates preserve both facts via revision checks; conflicting facts require review; schema version/migration tested. | 2, 3, 7 |
| AC09 | A05 | Updating Interests replaces prior interests, invalidates affected search/matches, retains historical terminal jobs, and uses target/location/seniority correctly. | 2, 5 |
| AC10 | A06 | Industry-neutral catalog; aliases canonicalized, default ML abbreviation; validated relation proposal only; no arbitrary relation persistence or invalid cycles. | 2, 3, 5 |
| AC11 | A06 | Equivalence/justified inheritance grants presence only; related skills do not prove possession; dated evidence supports years without overlapping double count. | 2, 5 |
| AC12 | A06 | Pure Qualification Resolver with explicit input is deterministic, read-only, no model/repository call; absent JD skill recorded without asking user. | 2, 5 |
| AC13 | A07 | Complete discovery, normalization, dedupe, eligibility and rank before tailoring; retain alternate links and prefer Indeed when appropriate. | 5 |
| AC14 | A07 | Max two expansions: alias/adjacent titles then related roles; no location expansion or junior-to-senior leap; same quality thresholds. | 5, 9 |
| AC15 | A08 | Same job with changed URL/provider alias excluded before any LLM if APPLIED or SKIPPED, across restart and Candidate updates. Distinct openings not merged. | 3, 5, 7, 9 |
| AC16 | A09 | Objective eligibility/license/mandatory degree with allowed equivalents; experience shortfall exactly 2 years allowed with penalty, greater than 2 skips; unknown facts not invented. | 5 |
| AC17 | A09 | Missing individual required skill does not auto-skip; required skill coverage below 50 skips, exactly 50 continues; score below 60 skips, exactly 60 qualifies. | 5 |
| AC18 | A09 | Preferred qualifications only add upside, record importance/gaps/evidence and scoring policy version; P02 scoring formula explicitly approved before changing it. | 5 |
| AC19 | A10 | One initial LLM request yields summary, adapted evidence bullets/skills and Cover Letter; no regenerated Candidate; no mutation or duplicated unrelated evidence. | 6 |
| AC20 | A10 | No fabricated metrics, dates, years, skills, employers or achievements; validate both documents; one automatic targeted repair, then hard fail/skip; only soft goals relax. | 6 |
| AC21 | A10 | Render one-page ATS-readable resume and Cover Letter even if optional; extraction roundtrip verifies PDF; renderer never reinserts unselected evidence. | 6 |
| AC22 | A11 | Max 2 application workers and browser contexts, default 2 tailoring workers/ready queue; one active LLM inference. Ready queue bounded; rolling refill. | 4, 7, 8 |
| AC23 | A11 | Common batch includes shared Candidate once and separated job contexts/field IDs, types, options, length constraints; one call per nonempty synchronized round; no timer-based microbatch. | 7 |
| AC24 | A11 | Empty participant, worker completion, skip, cancellation, technical failure, user block and newly assigned job cannot deadlock barrier; new membership begins next round; test both workers blocked. | 7 |
| AC25 | A11 | Reusable duplicate semantic question asked once, scoped by country/employer/currency/units; commit fact once; independent release A before B while A collects next fields; job-specific answers not global. | 7 |
| AC26 | A11 | Goal counts confirmed submits only; shrink available slots as target approaches, including ambiguous-outcome reservation; never overrun target; next eligible ranked job after skip. | 7, 9 |
| AC27 | A12 | Exactly two graph types (Tailoring/Application); extraction/search/matching/analyzer normal use cases; unique thread IDs, native InMemorySaver, no persisted checkpoint DB. | 6, 7 |
| AC28 | A12 | Native interrupt/resume and conditional loops; bounded retries, minimal typed state IDs/revisions, no browser handles/secrets, no repeat side effects on node replay. | 6, 7 |
| AC29 | A12 | Python fills known fields deterministically. ToolNode fallback only for unknown UI; validated allowlisted tools, bounded attempts and progress checks; no general submit tool. | 7 |
| AC30 | A13 | Shared LLMPort/Gateway/Queue + ChatOllama adapter; schema validation, bounded technical retry, context limit; one model call at a time, priority Application before Tailoring; final analyzer at end. | 4, 7, 9 |
| AC31 | A13 | Gateway has no Candidate/Job business rules and does not form application batches; fake adapter proves provider substitution and cancellation. | 4, 5 |
| AC32 | A14 | Central pure BlockerPolicy routes CONTINUE/RETRY/ASK_USER/SKIP_JOB/REQUIRE_APPROVAL; no independent decisions by browser/LLM; table-driven policy tests. | 7 |
| AC33 | A14 | Account creation/recovery and supported email/SMS verification for authorized own accounts only; scoped MCP, sender/domain binding; no secrets/OTP in model, logs or graph; unsupported auth asks/skips. | 7 |
| AC34 | A14 | No inferred protected traits or material legal facts; work authorization and sponsorship separate and country-scoped; references truthful, signature/consent authorized, sensitive fields not sent to model. | 7 |
| AC35 | A14 | Payment, identity verification, mandatory video interview skip; user performs formal assessment or interview scheduling; additional docs ask/store privately; CAPTCHA uses supported human verification only. | 7 |
| AC36 | A15 | No earlier tailoring approval; final review shows exact current PDF/letter/answers/score; only Submit or Revise; revision updates affected attachments and invalidates prior approval, no rematching. | 6, 7, 8 |
| AC37 | A15 | Default explicit final approval; existing no-submit-tool boundary intact until reviewed P05 migration; revision-bound authorization; synthetic tests prove no accidental submission. | 7, 8 |
| AC38 | A16 | Permanent skip records exact job/title/company/link/stage/reason, removes only that generated resume, not master/other jobs; no interrupt solely to notify; slot released. | 3, 7, 9 |
| AC39 | A17 | Final report counts requested vs confirmed, lists applied/skipped and unresolved outcomes/shortfall; analyzer includes gaps from skipped jobs, one call suggests three projects. | 9 |
| AC40 | A17 | Optional Notion integration only confirmed APPLIED; disabled means no call; integration failure does not alter applied status. | 9 |
| AC41 | A18 | REST typed commands and SSE, backend authoritative; events after committed state; bounded in-process EventBus, no external broker or business-event chains. | 8 |
| AC42 | A18 | Authorized ack cannot exceed produced cursor; duplicate ack/replay safe; gap gets authoritative snapshot; disconnect not cancellation; no oversized-critical rejection or lost pending action. | 8 |
| AC43 | A19 | Single composition root constructs injected dependencies; no BaseRepository, service locator, global side-effectful initialization, or DI framework; resources close on shutdown. | 1, 8, 9 |
| AC44 | A20 | Transient failures retry only within configured bounds; recoverable UI -> fallback/user; unrecoverable -> skip. Unknown submit persists attempt and reservation, verifies before retry, no blind submit or false APPLIED. | 3, 7 |
| AC45 | A20 | Restart preserves terminal history and unresolved attempts, not graph/browser state; interrupted run distinguished from skipped/applied. | 3, 7, 9 |
| AC46 | A21 | CredentialStore backed by macOS Keychain, SQLite only references; fake credential tests; no plaintext fallback, private data outside Git, no secret reads by coding agents. | 3, 4, 7, 9 |
| AC47 | A22 | Pydantic Settings centralizes worker/model/threshold/timeouts/approval/paths/MCP limits; invalid values fail validation; no secrets embedded in defaults. | 4, 8 |
| AC48 | A23 | Unit/integration/workflow/architecture tests; five-gate receipts; frontend scripts for UI work; no actual submissions or live model in default tests. | all |
| AC49 | A24 | Lightweight native redacted logs with run/job context; bounded rotation; no monitoring framework or personal/raw prompt payloads; benchmark contract separate. | 8, 9 |

## Deferred acceptance obligations (not implementation targets now)
D01: `benchmark.py` future quality/performance/model comparison on fixed synthetic Candidate, ten varied jobs and forms; measure one/two/three worker modes, tokens, latency, memory and supported GPU metrics. No dataset or actual benchmark runs required before core migration unless owner authorizes. D02: no multi-user, external broker, durable graph restart recovery, cloud model expansion, extra monitoring or non-macOS credential implementation in scope.

## Final traceability receipt
For each AC case record `case_id`, `decision_id`, `phase`, `code path:symbol`, `test path:test_name` or review evidence, command/exit status, verdict and exception reason. Use sanitized evidence. Keep the final index in `docs/features/architecture-migration/acceptance-receipt.md` (generated by development agents, not by this kit). Do not mark a case PASS until its required behavior is observed or independently reviewed.
