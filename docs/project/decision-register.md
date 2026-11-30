# Decision register — current authority

Latest explicit decisions override older docs. **A** = approved behavior; **P** = proposed technical detail requiring design validation; **D** = deferred. No agent may silently promote P/D to A. Source: current design discussion and verified archive inventory (source-notes). If implementation exposes conflict, update feature ADR and obtain appropriate approval rather than inventing policy.

| ID | Status | Decision / normative source |
|---|---|---|
| A01 | A | Single-user local job assistant; one active Candidate; product.md |
| A02 | A | Domain-first DDD, Hexagonal, Modular Monolith, Event-Driven notification approach; architecture.md |
| A03 | A | Python/FastAPI, React/TS/Electron, Pydantic, Ollama/ChatOllama, LangGraph, Playwright, JobSpy, MCP; architecture.md |
| A04 | A | Native sqlite3, one DB, hybrid Candidate JSON + relational records, migrations, WAL, no ORM; persistence.md |
| A05 | A | Candidate schema_version/revision, direct entities, stable merge, Interests; product.md |
| A06 | A | Skill/relationship/experience contract and pure resolver, no missing-skill questions; matching-tailoring.md |
| A07 | A | Search complete then rank, max two expansion passes, no geography expansion; product.md |
| A08 | A | APPLIED and SKIPPED permanent exclusion regardless of reason; product.md |
| A09 | A | Hard criteria, >2 years shortfall, 50% required coverage, 60 overall threshold; individual missing required skill not auto-skip; matching-tailoring.md |
| A10 | A | One shared tailoring generation, one-page resume, always Cover Letter, factual QC and bounded repair; matching-tailoring.md |
| A11 | A | Two Application Workers, two tailoring workers/ready queue default, shared synchronous batch, no microbatch, independent human release, dedupe, rolling refill, dynamic remaining target; workflows.md |
| A12 | A | Only two LangGraph types, native InMemorySaver, no persistent checkpoints, minimal state, conditional loops, ToolNode only fallback; workflows.md |
| A13 | A | LLM Port/Gateway/Queue + Ollama Adapter, one active call, Application > Tailoring > end-run Analyzer; workflows.md |
| A14 | A | Central BlockerPolicy decisions; auth/account/verification and user questions; security-blockers.md |
| A15 | A | Pre-submit displays docs, two options Submit/Revise, no earlier tailoring approval; default manual approval with configurable opt-out; security-blockers.md |
| A16 | A | Skip cleanup generated resume, keep reason/history, next job; product.md |
| A17 | A | End-run report, three career projects in one call, optional Notion only APPLIED; product.md |
| A18 | A | REST + SSE + asyncio EventBus, backend authoritative, no external broker; api-events.md |
| A19 | A | Constructor DI, bootstrap, no DI framework or BaseRepository; architecture.md |
| A20 | A | Bounded errors/recovery; verify uncertain submit, no blind retry; workflows.md |
| A21 | A | Keychain restored as final decision, private data outside Git; security-blockers.md |
| A22 | A | Pydantic Settings, config policy limits; architecture.md |
| A23 | A | Four testing levels, offline synthetic, benchmark separate; testing-benchmark.md |
| A24 | A | Lightweight logs, no standalone monitoring framework; testing-benchmark.md |
| P01 | P | Proposed package tree, exact class/port signatures and migration bridges; source-grounded design required. |
| P02 | P | Exact scoring weights (40/30/10/10/10 proposed), bonus denominator, transferable contribution, AND/OR/unknown years and tie-breaker. Preserve confirmed thresholds. |
| P03 | P | SQLite DDL/aliases, migration versioning, busy timeouts, exact path, connection and revision strategy. |
| P04 | P | Batch round membership/barrier implementation, retry/timeouts, context cap, fairness, tool limits. No microbatch. |
| P05 | P | Exact final submission contract and opt-out semantics: existing manual-click prohibition remains until safe reviewed migration. No LLM/MCP submit capability. |
| P06 | P | Electron packaging, local authentication/session binding, SSE compatibility and oversized-critical fallback implementation. |
| P07 | P | Direct Keychain migration details, existing encrypted vault import, no insecure fallback. |
| P08 | P | Exact feature phase plan, five-gate enforcement and native client registration compatibility; five-gate approach already in repo and proposed as mandatory for upgrade. |
| D01 | D | Benchmark dataset and measurement runs after core refactor; define contract, do not divert initial effort. |
| D02 | D | Multi-user, persistent graph restart recovery, cloud provider expansion, Windows/Linux credentials and extra monitoring not in scope. |

## Superseded rules to remove from live instructions
Global five-layer tree as final architecture; JSON stores as target persistence; plaintext/private credential JSON or custom master password as target; four/all-purpose graphs; three application workers; fixed serialized job loop; microbatching; skill-discovery questions for absent JD skills; repeat SKIPPED after changes; mandatory approval of every tailoring draft; legacy direct LLM access. Preserve useful existing behavior/tests until corresponding approved migration phase. Historical feature docs may retain as-is descriptions, labeled historical. Do not weaken hard-PII, anti-bot or factuality controls.

## Verification index
`acceptance-matrix.md` maps A01–A24 to observable behavior and proposed implementation phases. It is an acceptance contract, not a claim of completed implementation. Every approved decision must be accounted for at final verification.
