# System Architecture

Think of `job_automation` as a **modular monolith built with Hexagonal Architecture (Ports and Adapters)**. If you are new to the codebase, this guide explains how the packages fit together, why the boundaries are strict, and where to make changes safely.

---

## The Core Idea: Keep Business Logic Boring and Pure

Most bugs in LLM-backed automation happen when business rules, database queries, prompts, and browser selectors get tangled together in the same function. Once they are mixed, you cannot test matching logic without a live inference service or Chrome.

We prevent that by splitting the codebase into four concentric layers:

1. **Domain (`<context>/domain/`)**: Pure Python and Pydantic models, validation rules, scoring, grounding, and field policies. **Zero** SQLite, HTTP, LangChain, LangGraph, Patchright, JobSpy, or filesystem imports.
2. **Application (`<context>/application/` & `ports.py`)**: Use-case services that coordinate workflows. They talk to the outside world *only* through narrow `Protocol` interfaces defined in `ports.py` (like `LLMPort`, `PagePort`, `MailPort`, `CredentialStore`).
3. **Orchestration (`orchestration/`)**: LangGraph state graphs that manage durable pauses/resumes (`run_graph.py`) and the bounded browser tool loop (`form_graph.py`). Even here, routing decisions live in pure stdlib/DTO functions (`run_edges.py`).
4. **Infrastructure (`infrastructure/`) & Entrypoints (`entrypoints/`)**: Concrete adapters (SQLite, model transport, Patchright, Greenhouse HTTP, MCP/IMAP mail, OS Keychain, ReportLab PDF writer, JSONL traces) wired together in one place: `entrypoints/bootstrap.py`.

These boundaries let tests exercise business rules without running a live model or an employer site. Import boundaries are enforced automatically by `tests/architecture/test_import_boundaries.py` and `tests/architecture/test_langgraph_boundary.py`.

---

## High-Level System View

v1 runs on NVIDIA Build only; the Ollama and Groq adapters are paused (kept, frozen). See [model data policy](security.md#2-hard-pii-and-model-data) for what reaches NVIDIA.

```mermaid
flowchart LR
    U["User"] --> APP["Terminal App & CLI<br/>(entrypoints/app.py)"]
    APP --> RUN["Run Pipeline & LangGraph<br/>(jobs/application/pipeline.py → orchestration/run_graph.py)"]
    RUN --> DB[("SQLite application.db<br/>& run-state.db")]
    RUN --> FS["Private Files<br/>(tailored PDFs, traces, locks)"]
    RUN --> DIARY["Run Diary<br/>(anonymized Markdown, docs/run-diary/)"]
    RUN --> KC["OS Keychain<br/>(KeyringStore)"]
    RUN --> LLM["LLMPort<br/>(NVIDIA Build; Ollama and Groq paused)"]
    RUN --> JS["Job Boards<br/>(Greenhouse API)"]
    RUN --> BR["Chrome via Patchright<br/>(infrastructure/browser/)"]
    RUN --> MAIL["Email Verification<br/>(MCP Mail → IMAP, frozen for v1)"]
```

---

## The Automatic Loop (`auto`)

`run_auto` (`entrypoints/_auto.py`) wraps small runs of the run graph in an outer loop, so one command works through every matching Greenhouse posting without the run state or memory growing with it. Each round has fresh ports and a new run id, at most five postings, and no checkpoint; the run lock is held across rounds.

```mermaid
flowchart TD
    START["auto, or start resume.pdf"] --> FACTS["Ask missing work authorization"]
    FACTS --> LIST["Board catalog, list without content"]
    LIST --> GATE["Cheap gates, 0 model calls"]
    GATE --> EMPTY{"Anything left?"}
    EMPTY -- no --> DONE["Summary, exit (or wait, with --watch)"]
    EMPTY -- yes --> CYCLE["One graph run: extract, match, tailor"]
    CYCLE --> REVIEW["Owner approves, rewrites or skips"]
    REVIEW --> FILL["Fill the form; owner solves any CAPTCHA"]
    FILL --> SUBMIT["Owner clicks Submit; a new confirmation is detected"]
    SUBMIT --> ASK["Ask unanswered questions, fill those forms again"]
    ASK --> GATE
```

The owner is reached through one protocol, `OwnerPrompts` (`entrypoints/_prompts.py`): `review`, `pause`, `select`, `ask` and `handoff`, with `RunEvent` progress messages that carry no contact details. The terminal implements it; a web page can implement the same one.

The loop ends on nothing left, the daily application cap, a stop request, or three rounds that settle nothing new. A posting handed to the owner is recorded as `parked: SUBMIT_UNCONFIRMED` before the click, then `applied: OWNER_SUBMITTED` or `parked: NOT_SUBMITTED`. When tailoring fails its gate, `TailoringService.fallback` renders the confirmed profile as the master résumé by code.

**Rate limits and outages.** The HTTP adapter raises `LLMUnavailable` (429, 5xx, connection errors) with `Retry-After`. `RetryingLLMPort` (`shared/llm_retry.py`) waits and retries it, outside the serialising lock and the egress guard, so every attempt is masked and a waiting request blocks nobody. If it still fails, the run stops with `run:model_unavailable`, records nothing for the posting, and `auto` pauses before the next round.

---

## Package Map: Where Everything Lives

```text
src/job_automation/
├── __main__.py              # `python -m job_automation` entry shim
├── entrypoints/
│   ├── app.py               # Single CLI argparse tree + interactive terminal menu
│   ├── _intake.py           # Intake & profile CLI command handlers
│   ├── _job_search.py       # `run` and `extract` commands, terminal prompts, form stage wiring
│   ├── _auto.py             # `auto`: the unattended loop and its terminal prompts
│   ├── _prompts.py          # What a front end asks the owner (OwnerPrompts, RunEvent)
│   ├── _run_driver.py       # Live run session & interactive interrupt driver
│   ├── bootstrap.py         # The ONLY composition root wiring concrete adapters
│   ├── run_diary.py         # Anonymized Markdown run diary (did / expected / actual + issue entries)
│   └── config.py            # Validated AppSettings (.env + JOB_AGENT_* overrides)
├── candidate/               # Candidate aggregate, PII scrubbing, merge, v1→v3 migration
├── skills/                  # Canonical skill catalog (cycle-free DAG) & pure experience resolver
├── jobs/                    # JobPreferences, OD-25 dedupe, site classifier, matching & W3 ranking
├── tailoring/               # Evidence ranking, fact-grounded writer brief, document gate, résumé renderer
├── forms/                   # Form field policy, 3-level matrix, SecretVault, SubmissionGate, FormService
├── resolve/                 # Parked-posting resolution & end-of-run gap recommendations
├── orchestration/
│   ├── run_graph.py         # Durable LangGraph state graph for `run` (SqliteSaver + interrupts)
│   ├── run_edges.py         # Pure Python conditional edge routing (zero LangGraph/LLM imports)
│   └── form_graph.py        # Ephemeral bounded LangGraph ToolNode loop for Auth + Form
├── infrastructure/
│   ├── llm/                 # Model transports, token budget helper, versioned prompts
│   ├── storage/             # SQLite WAL repositories, forward migrations (0001–0007), atomic file repos
│   ├── documents/           # PDF/DOCX/TXT/MD decoder (strips PDF bullet glyphs locally, no candidate-layer import) & deterministic 1-page ReportLab PDF writer
│   ├── browser/             # Patchright JD reader & windowed Chrome form controller
│   ├── search/              # Greenhouse JSON, description sanitizing and employer text fetch
│   ├── mail/                # MCP mail adapter + IMAP fallback (frozen for v1: Greenhouse needs no sign-in)
│   ├── secrets/             # OS Keychain credential adapter (single `job-automation` service)
│   ├── locking/             # Cross-process advisory locks (SerializedLLMPort, AsyncSearchLease)
│   ├── tracing/             # User-only (0600) JSONL trace sink & TracingLLMPort
│   └── plain_text.py        # Untrusted HTML/markup sanitizer
└── shared/                  # Typed errors, IDs, model interfaces and trace schema
```

### Extension points

`GreenhouseAdapter` in `infrastructure/search/` implements `JobSearchPort`. It lists boards from the stored catalog (or a debug board list) without content, with bounded concurrency and retries, classifies each location (`location.py`) and matches titles against the profile's search plan (`jobs/domain/search_plan.py`) or one explicit phrase. Before cutting the batch it drops postings that history has already settled (`unhandled`, by `precheck_route`), with failed ones last; an empty result sets `RunReport.nothing_left`. An employer-domain link is replaced by Greenhouse's embed form URL and never followed. `describe` downloads one posting's description only at the job-description step and reports `SearchStats`. Use the same boundary for future providers. An application URL filter does not control which provider returns postings.

Browser implementations supply `PagePort`. A future accessibility driver must keep the same privacy, human verification and submission boundaries. No driver is a fallback for denied access.

### Bounded Context Responsibilities

| Context | What it owns | Key rule to remember |
| --- | --- | --- |
| **`candidate`** | `Candidate` aggregate (`PersonalInfo`, `ApplicationProfile`, work history, projects, education, credentials), local PII scrubbing, merge, and `v1 → v2 → v3` payload upgrades. | Never overwrites the master résumé; uses optimistic locking (`revision`) so stale updates fail safely. |
| **`skills`** | Industry-neutral `SkillCatalog`, alias normalization, validated directed relations (`equivalent_to`, `implies`, `related_to`), and the pure qualification/experience resolver (`skills/domain/resolver.py`). | `related_to` never grants ownership; inherited skills prove presence, never invented years. Zero DB or LLM calls inside the resolver. |
| **`jobs`** | `JobPreferences`, posting normalization, cross-provider deduplication (`apply_key` / employer + requisition ID), ATS host classification (`sites.py`), matching (`match_job`), and batch ranking (`rank`). | Permanent `applied`/`skipped` history filters postings *before* spending any LLM calls. |
| **`tailoring`** | Selecting and scoring candidate evidence, building the compact writer brief, grounding résumé bullets against confirmed facts, running the document gate, and rendering structured text + 1-page PDFs. | The model writes only summary, bullets, and cover letter prose; Python renders all headers, employers, titles, dates, and contacts. |
| **`forms`** | Deterministic pre-filling, 3-level field classification, opaque `SecretVault` handles (`cred_N`, `otp_N`), `FormToolbox`, `AccountService`, and the fail-closed `SubmissionGate`. | Neither `FormToolbox` nor any model ever gets a submit tool or raw secret values. |
| **`resolve`** | Listing parked postings, batching missing questions by scope (employer vs. country), resuming selected postings, and ranking shared skill gaps for end-of-run recommendations. | Answers immediately update their exact scope and never leak across unrelated employers. |

---

## How LLM Context Shaping Works (`chunk_jd`)

If you look at `infrastructure/llm/job_inference.py`, you might wonder why we wrote a deterministic section chunker (`chunk_jd`) instead of handing a raw job description to inference.

Raw job postings create four problems regardless of provider:

1. **Most of a posting is noise.** Company history, perks, salary disclaimers, and equal-opportunity paragraphs often make up 60–70% of the text and dilute attention away from actual requirements.
2. **Hard context windows.** Input and output consume the endpoint's finite context. Leave room for structured JSON output and use bounded inputs.
3. **Weak middle-of-document recall.** Long unstructured text can cause models to miss skills buried mid-page or confuse nice-to-have items with hard requirements.
4. **Prompt injection surface.** Job descriptions come from untrusted third parties and can contain tag-like or instruction-like strings.

### What `chunk_jd` Does (0 LLM Calls)

1. Splits the posting along heading lines into six predictable keys: `about_company`, `responsibilities`, `requirements`, `skills`, `keywords`, and `unlabeled`.
2. Drops non-requirement sections (benefits, perks, salary, how-to-apply, culture, EEO) and excludes fixed Workday/ATS metadata footers (`Job Family Group`, `Time Type`, closing any open `requirements` section).
3. Routes headingless lines with requirement signals (years of experience, required/preferred cues, visa/sponsorship, degree, clearance, or 2+ catalog skills) directly into `requirements`, capping remaining `unlabeled` text at 1,500 characters on a clean line break.
4. Computes `keywords`: catalog skill names matched anywhere in the posting, giving the model reliable deterministic anchors.
5. Keeps every line verbatim so downstream grounding (`evidence_lines`) can verify every extracted requirement against real source text.
6. Escapes any `<untrusted_job_chunks>` tags in the text and puts the fixed system rules + few-shot example first so repeated requests share a stable prefix without assuming provider-side caching.

### Inference Boundary

- **Explicit input and output budgets:** Bound requests before dispatch. Oversized prompts fail rather than truncating silently.
- **Structured responses:** `HttpChatLLMAdapter` sends strict `json_schema` payloads with automatic `json_object` fallback on 400 errors; every provider response is validated with Pydantic and deterministic grounding.
- **Local orchestration:** Keep model calls behind `LLMPort`; the project does not need a model to rank jobs, render PDFs, gate legal or personal fields, or approve the final submission.
- **Metadata-only tracing:** Every call logs model, prompt version, token counts, latency, and error code to user-only JSONL traces—never raw prompts or personal data.

---

## Hexagonal Layers and DDD Rules

Keep these practical conventions in mind whenever you write or review code here:

- **Runtime and layout:** Python 3.13 inside `.venv`. `src/job_automation/` root holds only `__init__.py` and `__main__.py`. There is one CLI parser in `entrypoints/app.py`, one composition root in `entrypoints/bootstrap.py`, and one settings model in `entrypoints/config.py`.
- **Strict import direction:** `domain/` imports no `application`, `infrastructure`, `entrypoints`, `sqlite3`, `langchain*`, `langgraph`, or browser libraries. `langgraph` is imported *only* by `orchestration/run_graph.py`, `orchestration/form_graph.py`, and `entrypoints/bootstrap.py`. `orchestration/run_edges.py` uses stdlib and `jobs.application` DTOs only.
- **Composition without magic:** Concrete adapters are constructed in `entrypoints/bootstrap.py` and passed via constructors. No generic `BaseRepository`, no service locator, no DI container framework, and no catch-all `utils.py`.
- **LangChain / LangGraph + lean HTTP adapters:** Use `HttpChatLLMAdapter` over `httpx` for NVIDIA Build (the paused Groq path shares it; paused local Ollama uses `ChatOllama`), and LangGraph (`StateGraph`, `ToolNode`, `SqliteSaver`, `interrupt`) for durable orchestration.
- **Least code, root-cause fixes:** Reuse stdlib or installed dependencies before adding new abstractions. Keep functions readable and low-complexity; avoid speculative options or unused wrappers.
- **Strict typing & clean lint:** Annotate every function. `ruff check src tests` (120-char line length) and strict `mypy --no-incremental src tests` (with the Pydantic plugin) must pass with zero warnings. Avoid bare `Any`; input DTOs use `extra="forbid", strict=True`; patch semantics check `model_fields_set` instead of truthiness (`x or current`).
- **Typed, value-free errors:** Never swallow exceptions silently, and never catch `asyncio.CancelledError`. Translate third-party library errors (browser, HTTP, model SDK) into typed `DomainError`, `LLMError`, or `PageError` carrying sanitized reason codes—never raw vendor text that might echo typed form values or personal data.
- **Short database transactions:** One SQLite database in WAL mode with `foreign_keys=ON`, parameterized `?` queries, forward-only numbered migrations, and `revision` compare-and-swap updates. Never hold an open DB transaction across an LLM call, browser wait, or human pause.
- **Bounded loops & idempotent side effects:** Process one active posting at a time, cap every retry/revision loop, and reserve side effects (such as final submit attempts) before executing them so resuming never duplicates an action.
