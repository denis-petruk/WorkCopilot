# Target architecture — DDD + Hexagonal + Event-Driven Modular Monolith

**Status:** architectural decisions approved; concrete packaging/path choices below are proposed and subject to source-grounded design. Existing global layers migrate incrementally. Avoid needless abstractions; keep reusable business behavior.

## C4 context/container view
```mermaid
flowchart LR
 U[Local user] --> UI[Electron / React / TypeScript]
 UI -->|Loopback REST commands| API[FastAPI modular monolith]
 API -->|SSE events| UI
 API --> DB[(SQLite)]
 API --> FS[Private filesystem]
 API --> KC[macOS Keychain]
 API --> LLM[Local Ollama]
 API --> JS[JobSpy / job boards]
 API --> PW[Playwright / employer sites]
 API --> MCP[Optional email/SMS/Notion MCP]
```
The backend owns application state. One deployable backend, one local desktop shell; no distributed architecture. Electron currently absent in archived `frontend/package.json`; add as an explicitly planned shell change, not an assertion that it exists.

## Proposed component/package organization
```text
src/job_automation/
  bootstrap.py                 # sole composition root
  config.py                    # Pydantic Settings
  candidate/                   # domain, use cases, public ports/contracts
  skills/                      # canonical catalog, qualification relationships
  jobs/                        # discovery, normalized posting and history identity
  matching/                    # pure resolver, eligibility, score, match use case
  tailoring/                   # evidence, delta, quality and rendering ports
  applications/                # aggregate, fields, blocker policy, review/submit
  orchestration/               # run coordinator, batch coordinator, graph builders
  infrastructure/              # SQLite, Ollama, Playwright, filesystem, MCP, keychain
  presentation/                # FastAPI, DTOs, SSE, static frontend wiring
  shared/                      # small typed common IDs/errors/events if justified
frontend/                      # retain React app and DESIGN.md
```
Use domain-first packages; split `domain.py`, `use_cases.py`, `ports.py`, `models.py` further only when justified. Do not create empty folders or force every module to have a repository. Existing `src/domain`, `src/application`, `src/persistence`, `src/infrastructure`, `src/presentation` are legacy during migration; each phase lists moved symbols and permitted temporary import bridges with removal milestone. Preserve `job-agent` entry point during migration; update setuptools packaging only when target imports and entry-point tests pass. Final package name and path reviewed in design.

| Module | Owned behavior | Public dependencies |
|---|---|---|
| Candidate | One aggregate; extraction/merge/interests/profile answers | parser and LLM ports, CandidateRepository |
| Skills | Catalog, aliases/relations, evidence resolution rules | SkillRepository; no Candidate mutation |
| Jobs | Posting normalization/identity/dedup/search | scraper and JobRepository, history read contract |
| Matching | Eligibility, coverage, deterministic score/gaps | Candidate/Job/Skill read contracts |
| Tailoring | Evidence selection, delta, quality, artifact generation | matching/candidate/job contracts, LLM and renderer ports |
| Applications | Form policy, account/verification orchestration, lifecycle/review | job/candidate/tailoring contracts; browser, credential, mail ports |
| Orchestration | Run quotas, queue, sync batch, graph lifecycle, final analyzer | public use cases; no SQL/provider imports |

## Dependency direction
Within each module: domain -> only pure domain/value contracts and necessary standard/typed libraries; use cases -> domain and ports; adapters -> port contracts. Other modules use explicit public contracts, not private classes/repository implementation. Presentation -> application services. Bootstrap is the only composition root that sees concrete adapters and constructs instances through constructor injection. No circular module dependencies, service locator, global mutable state or generic BaseRepository. No SQL, LLM, network, browser, file I/O or LangGraph in domain. Protocol ports only for meaningful external boundaries, not every pure function. Pure policy decisions are deterministic and unit-testable.

## Event-driven design
Application/domain events describe past facts, not commands. Publish only after state change and persistence succeeds; core sequencing remains direct calls and LangGraph, not asynchronous event chains. In-process typed EventBus using asyncio; noncritical observers must not block workers. Backend state is source of truth; SSE is notification transport, not durable source of truth. Critical interrupts/review/completion must remain reconstructable from backend state with acknowledgement/replay semantics. No Kafka, Redis, RabbitMQ, distributed queues or Event Sourcing. See api-events policy.

## Composition and lifecycle
One bootstrap constructs settings, shared DB connection factory/repositories, event bus, credential store, LLM adapter/gateway, browser factory, use cases, graph builders, run coordinator and API. Close resources on shutdown, cancel tasks, release contexts and LLM workers; no module-level side-effectful initialization. sqlite3 blocking operations must not monopolize event loop (short transactions; bounded thread offload when justified); no long DB transaction across LLM/browser waits. One Chromium process, isolated browser contexts per active job; lifecycle owned by browser adapter/coordinator.

## Cross-cutting decisions
Local private data directory outside repository; structured redacted lightweight rotating logs for diagnostics; benchmarks separate. Pydantic Settings for adjustable policy, model/context, worker counts, thresholds, timeouts, paths, manual approval and MCP switches. Existing default 8192 context from repo is baseline to measure, not a promise that two full contexts fit. One active LLM request, one model resident; no parallel independent model requests. Provider adapters abstract SDK; local ChatOllama first.
