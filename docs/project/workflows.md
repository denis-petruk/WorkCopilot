# Runtime orchestration — approved design and proposed contracts

## Why LangGraph is used
Only stateful cyclic flows need graphs. Candidate extraction/update, search, matching/ranking and end-of-run career analysis are Python Use Cases. `TailoringGraph` and `ApplicationGraph` are the two graph types. `RunCoordinator` is a plain asyncio application service; `BatchCoordinator` owns application-question synchronization; no large all-in-one graph, no recursive Python call stack, no custom checkpoint database. Use native `StateGraph`, conditional edges, `interrupt`/`Command(resume=...)`, `InMemorySaver`. Separate `thread_id` per job workflow. Replaying a node after interruption must not repeat irreversible actions. Keep side effects outside an interrupt node or make them idempotent. Store identifiers, revisions, question/answer IDs and stage/results in minimal typed state; Candidate/Job records live in SQLite. Avoid live browser objects, locks, secrets or full model history in checkpoint state. Per-thread execution lock; stale resume requests rejected.

## Data flow
```mermaid
flowchart TD
 C[Candidate + interests] --> S[Search / dedupe / prior exclusions]
 S --> M[Extract requirements / deterministic match / rank]
 M --> R[RunCoordinator]
 R --> T[TailoringGraph background]
 T --> Q[Ready queue]
 Q --> A[ApplicationGraph worker 1]
 Q --> B[ApplicationGraph worker 2]
 A --> X[BatchCoordinator]
 B --> X
 X --> G[LLM Gateway / single active call]
 G --> X
 X --> A
 X --> B
 A --> H[Human question/review queue]
 B --> H
 H --> A
 H --> B
 A --> O[Confirmed terminal outcome]
 B --> O
 O --> R
 R --> Z[Final report / Career Analyzer]
```

## TailoringGraph nodes and routing
```mermaid
flowchart TD
 E[select_evidence] --> G[generate_delta_and_letter]
 G --> V[validate_documents]
 V -->|pass| P[render_and_verify]
 V -->|repairable, budget remains| F[repair_selected_parts]
 F --> V
 V -->|hard failure exhausted| S[skip_with_reason]
 P -->|valid| R[ready]
 P -->|unrecoverable| S
```
One automatic targeted repair per generation attempt. Soft-only quality shortfall is handled by explicit policy, not false claims. Revision initiated at final review re-enters targeted generation/validation/export, updates uploaded files, returns to review. No matching rerun.

## ApplicationGraph nodes and conditional edges
```mermaid
flowchart TD
 O[open_or_resume_page] --> B[inspect_auth_and_blockers]
 B -->|known action| A[deterministic_browser_action]
 A --> B
 B -->|normal page| I[inspect_fields]
 B -->|unknown UI| F[LLM fallback planner]
 F -->|allowed tool| T[ToolNode]
 T --> B
 F -->|budget exceeded| K[BlockerPolicy]
 B -->|blocker| K
 K -->|retry| B
 K -->|ask| H[human interrupt]
 H --> I
 K -->|skip| S[record skip / cleanup]
 I --> D[fill_known_fields]
 D --> Q[collect_unresolved_fields]
 Q -->|some| X[await shared batch]
 X --> Y[validate and fill answers]
 Q -->|none| Y
 Y -->|needs user| H
 Y -->|continue| N{page complete?}
 N -->|next / conditional fields| I
 N -->|final form| R[review snapshot / interrupt]
 R -->|revise| V[revise documents / reupload]
 V --> R
 R -->|approved| U[authorized submission path]
 U --> C{verified outcome?}
 C -->|confirmed| P[record APPLIED]
 C -->|uncertain| W[reconcile / no blind retry]
```
This is logical routing, not an exact API signature or graph implementation. Authentication/verification has bounded state and explicit failure routes; skip/ask decisions come only from BlockerPolicy. ToolNode fallback accepts allowlisted scoped actions with validated arguments. No arbitrary JavaScript, raw shell, credentials or final-submit capability. LLM suggests action only if deterministic code cannot resolve UI; tools execute through adapter and return sanitized observations. Bound tool steps and detect no progress; default limit proposed in design. User interrupt, final approval and submission are separate nodes; development tests use fake ATS exclusively.

## Parallel workers and synchronized batch semantics
- Default `application_workers=2`, `tailoring_workers=2`, `ready_queue_size=2`; config limits, one active LLM call and one loaded model. Tailoring workers do not run LLM concurrently. Two independent Browser Contexts share one Chromium. Reserve capacity only for eligible jobs, keep documents bounded by ready queue; decrease slots with remaining target.
- No micro-batching, time-window timers or per-field calls. The active eligible workers in a batch round independently collect unresolved field descriptors (or signal no questions / terminal / blocked) and rendezvous at a common barrier. Snapshot membership for the round; a newly refilled worker joins the next round. Human-blocked workers are not required participants; rejoin after resumption. Done, canceled, or failed workers release their barrier membership. Avoid waiting for empty participants or including newly registered worker mid-round. This barrier algorithm is a proposed implementation of approved synchronous behavior; test liveness.
- Form shared request includes one minimal Candidate snapshot + relevant reusable answers/Interests/policy; per job include job description/company, evidence, tailored summary/letter excerpts, current questions, field type, allowed options, length/required constraints and stable `(application_id, field_id)` identifiers. Do not combine unrelated job contexts. Output structured array keyed by application/field ID with value/needs_human and evidence references. Reject unknown/duplicate/missing IDs, invalid option/type, stale revision; fill only validated answers. Job-specific creative questions use real experience and target company/role context.
- Dedupe truly reusable semantic questions using typed keys plus scope and units (country work authorization, salary currency/period, employer-specific conflicts); never merge merely similar wording. After LLM, user answers pending groups in worker order. Update Candidate via optimistic revision transaction once per reusable fact, broadcast to matching waiting fields, then resume each worker independently when its own group is complete. Job-specific values stay local. A resumed worker can browse and collect next round while user answers the other. Recheck revision before applying stale output; revalidate affected facts, not all jobs blindly.
- Batch coordinator handles participant cancellation, no questions, failure, and human interrupts. External delays use bounded retries/timeouts via policy, not microbatch scheduling. Explicit tests for one worker done, one blocked, both blocked, round membership refill, canceled task, no unresolved fields and stale answer. No deadlocks and no busy polling. Use bounded queues/async synchronization primitives.

## Sequence: user question release
```mermaid
sequenceDiagram
 participant A as Worker 1
 participant B as Worker 2
 participant C as BatchCoordinator
 participant G as LLMGateway
 participant U as User
 A->>C: fields round N
 B->>C: fields round N
 C->>G: one shared request
 G-->>C: typed answers
 C-->>A: answers + unresolved
 C-->>B: answers + unresolved
 C->>U: grouped unanswered questions
 U->>C: answers for worker 1
 C-->>A: commit reusable facts, resume
 A->>A: fill and inspect next page
 U->>C: answers for worker 2
 C-->>B: commit reusable facts, resume
 A->>C: next-round fields
 B->>C: next-round fields
```

## LLM priorities
Application question batches and browser fallback (proposed equal high priority) before queued tailoring; no preemption of an already executing inference. Candidate extraction/job extraction run in their own stage when needed. Final analyzer one invocation after processing. Shared gateway validates structure, measures request-level metrics for benchmark, bounds technical/schema retries, enforces context and concurrency. `BatchCoordinator`, not gateway, knows job semantics. Cancel pending requests and propagate typed errors; no retry for unsupported model capability or oversized context without explicit policy. Exact context sizes and priority numeric values configurable; baseline measured later.

## Submission & restart
Confirm actual successful submission via site evidence, not click or HTTP timeout alone. On ambiguous outcome store `SUBMISSION_UNKNOWN` (proposed explicit status), reserve slot and reconcile through permitted verification; never retry blindly. Persist attempt marker before side effect. Crash/restart does not resume graph/browser automatically; reconstruct permanent history and unresolved attempt records from SQLite, mark interrupted runs accurately. Do not convert uncertain result to APPLIED or SKIPPED. No extra checkpoint DB.
