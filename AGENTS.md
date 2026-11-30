# Job Automation — project agent contract

Local-first, single-user job discovery, factual résumé/cover-letter tailoring and application assistance. **Target:** domain-first DDD + Hexagonal modular monolith, Python/FastAPI, React/TypeScript (Electron shell proposed), one native SQLite database, LangGraph, Ollama/ChatOllama, Playwright, MCP. One local model call at a time; two Application Workers; never fabricate candidate facts.

## Current checkout is not yet the target
Working code remains the legacy five-layer tree (`src/domain`, `application`, `infrastructure`, `persistence`, `presentation`), JSON stores and one combined search graph. Treat it as the factual baseline and migrate incrementally through `docs/features/architecture-migration/`; do not describe legacy paths as final architecture and do not bulk-rewrite. Canonical target: `docs/project/architecture.md`. Decisions live in `docs/project/decision-register.md` (**A** approved, **P** proposed requiring design validation, **D** deferred). Never promote P or D to A.

## Authority and safety
- Latest explicitly owner-approved decisions and referenced project policies are normative. `docs/project/architecture.md` is the target, not evidence of current code. Existing feature history is evidence only; approved feature contracts may refine but not override policy. Escalate conflicts.
- Never inspect or export real résumés, secrets, Keychain entries, browser profiles, private databases, mailboxes or raw logs. Synthetic fixtures only. No live applications, real account changes, real mail reads, external publishes or pushes during development.
- **HITL:** nothing auto-submits. Current code must keep pausing for human review in headed Chromium and keep the absence of any submit or arbitrary-JS tool. Default explicit final approval; an opt-out only in an independently authorized, reviewed runtime mode. Never bypass CAPTCHA, anti-bot, access controls or verification requirements.
- **Hard PII** (SSN/SIN, DOB, passport/government ID, criminal history/record, credit/drug/clearance) bypasses Ollama and returns `needs_human=True`. EEO uses only explicit Candidate data or the form's decline option; work authorization comes from explicit scoped facts; referral/obligation answers come only from confirmed profile facts. Unknown required personal facts ask the user; never invent a legally binding claim.
- **Temporary test lane (`TEST_LANE_REMOVAL`):** `JOB_AGENT_TEST_LANE=1` may auto-skip `configure_email_mcp` and auto-approve `approve_review_job`, only with synthetic `FakeAtsBrowser`. `collect_single_field`, `review_submission`, hard-PII/record escalation, CAPTCHA detection and Submit absence are never excepted. Remove before release.
- Runtime data (`.env`, `credentials/`, `data/`, `resumes/`, `output/`, `.browser_profile/`, caches) stays outside Git and is read only when the user explicitly asks for local debugging. Stage exact paths only; never `git add .`; no AI co-author trailers.

## Routing and progressive context
| Task | Workflow |
|---|---|
| Multi-module, schema, API, workflow, dependency or security-boundary change | `research-codebase` → `design-feature` → `plan-feature` → `implement-feature` → `run-quality-gates` |
| Bug with known behavior | `fix-bug`: trace → failing offline test → minimal fix → five gates |
| Small single-boundary change | One scoped task, relevant standards, minimal edit, five gates |
| UI-only design | `frontend-design`; full workflow if contracts change |

Stages 1–3 write documentation only; code is written in stage 4 or step 3 of `fix-bug`. Fresh context per stage and per phase/reviewer. The lead coordinates and does not implement features in the main context. Load `AGENTS.md`, the assigned task packet and only 1–3 relevant `standards/*.md` files. No fabricated review, test or agent results; if a role is unavailable, say so and mark BLOCKED.

**Client harness (documented limitation):** a prior probe in this checkout showed Freebuff Desktop cannot spawn repository `.agents/*.ts` roles and only exposes its hosted helper. Run those roles inline from `.agents/agents/<name>.md` and disclose that the review is not independent. Skills under `.agents/skills/` do load. Codex uses `.codex/agents/*.toml`; Freebuff CLI loads `{cwd}/.agents` with `--trust-agents`. Re-verify before claiming a spawn.

## Architecture invariants (target)
- Pure deterministic domain; Pydantic typed contracts; no SQL, HTTP, LLM, browser or disk I/O in domain. Cross-module access through public application contracts/ports; concrete adapters are wired only in the bootstrap/composition root. No universal BaseRepository, DI framework or needless service abstraction.
- One SQLite database (native `sqlite3`, WAL, migrations, no ORM); documents/logs in a private filesystem; credentials through a Keychain port; native in-memory LangGraph checkpoints only. Typed in-process EventBus + REST/SSE; no external broker. Two ApplicationGraph workers and a shared synchronized batch; one gateway-serialized LLM call at a time.
- Preserve useful behavior/tests during migration. Change architecture tests only in the phase that moves the boundary, and keep stronger safety assertions. Never delete failing tests to pass.

## Definition of done
All five gates on the actual scoped diff: compile, offline pytest, Ruff, independent architecture review, independent security/privacy review. Frontend changes additionally require typecheck/lint/test/build. Record exact commands, exit codes, findings and scope. FAIL/BLOCKED stops phase advancement. See `standards/testing-standards.md` and `docs/agentic_workflow.md`.

**Traceability:** map assigned approved decisions to `docs/project/acceptance-matrix.md` IDs; use `docs/templates/agent-task-packet.md` for delegation. No case is complete without actual evidence; do not load the whole matrix for a narrow slice.
