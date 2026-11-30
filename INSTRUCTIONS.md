# Operator Guide — Job Automation

## 1. Environment Setup

Execute this prompt when setting up a new checkout or rebuilding the development environment.

```text
Prepare the Job Automation repository for development.

Read AGENTS.md and inspect the current repository state.

Requirements:

1. Confirm the repository root, current branch, Python version,
   Node.js version, and git status.
2. Preserve all pre-existing user changes.
3. Use Python 3.12, matching the supported CI matrix.
4. Prepare the environment using:

   uv venv --python 3.12 .venv
   uv pip install --python .venv/bin/python -e '.[dev,browser,test]'

5. Install frontend dependencies:

   cd frontend && npm ci

6. Verify the existing dependency resolution:
   - mcp>=2.3.0,<3.0.0
   - fastmcp>=4.2.0,<5.0

   Refer to:
   docs/features/architecture-migration/receipts/phase-01.md

   Do not restore historical dependency overrides unless a new
   dependency conflict is demonstrated.

7. Do not install Playwright browser binaries without explicit
   approval.
8. Do not install external agent skills.
9. Do not restore personal runtime data, credentials, browser
   sessions, candidate documents, or caches into Git.
10. Run the baseline quality gates and report existing failures.

Do not implement architectural changes.

Return:
- Environment status.
- Installed dependency versions.
- Baseline quality gate results.
- Existing repository changes.
- Blockers and required user decisions.
```

---

## 2. Research

**Execution:** fresh agent session.

**Skill:** `$research-codebase`

```text
$research-codebase

Conduct a source-grounded investigation of the Job Automation
architecture migration.

Feature slug: architecture-migration

Read:
- AGENTS.md
- prompts/01-research.md
- docs/project/decision-register.md
- docs/project/architecture.md
- Relevant existing migration documentation and receipts.

Inspect the actual implementation against the approved target
architecture.

The existing code may contain legacy five-layer components.
Distinguish current implementation from approved target design.

Investigate:
- Existing domain models and business logic.
- Current dependency direction and module boundaries.
- Persistence and repository implementations.
- Candidate and Job extraction.
- Matching and Tailoring pipelines.
- LLM integration and prompt management.
- LangGraph workflows.
- Browser automation and MCP tools.
- REST API, SSE and frontend integration.
- Existing tests and quality gates.
- Previously completed migration phases.

For every finding, provide exact path:line references,
function signatures, dependencies and relevant tests.

Classify findings as:
- Implemented.
- Partially implemented.
- Not implemented.
- Conflicting with approved architecture.
- Unverified.

Write findings to:

docs/features/architecture-migration/research.md

Research only.

Do not modify production code.
Do not recommend solutions during this stage.
Do not expose private runtime data.
Do not treat outdated documentation as implementation evidence.

Stop after producing the research artifact.
```

---

## 3. Architecture Design

**Execution:** fresh agent session after Research.

**Skill:** `$design-feature`

```text
$design-feature

Design the remaining Job Automation architecture migration
using the verified research artifact and approved project
decisions.

Feature slug: architecture-migration

Read:
- AGENTS.md
- prompts/02-design.md
- docs/features/architecture-migration/research.md
- docs/project/decision-register.md
- docs/project/architecture.md
- docs/project/acceptance-matrix.md

Load additional project policies and standards only where
relevant to the design.

Preserve all approved architectural decisions:

- Domain-Driven Design.
- Hexagonal Architecture.
- Modular Monolith.
- Internal Event-Driven approach.
- Native Python sqlite3.
- Repository Pattern without BaseRepository.
- Pydantic domain contracts.
- Constructor Dependency Injection.
- Single Composition Root.
- Shared LLM Gateway.
- Two Application Workers.
- Synchronized batching.
- LangGraph InMemorySaver.
- Deterministic browser operations with ToolNode fallback.
- REST API and SSE.
- macOS Keychain.
- Centralized Blocker Policy.
- Permanent exclusion of Applied and Skipped jobs.
- Manual submission review.
- Offline automated testing.
- Separate benchmarking.

Produce or update:

docs/features/architecture-migration/architecture.md

Include:
1. As-is architecture.
2. Target architecture.
3. C4 diagrams.
4. Data Flow Diagrams.
5. Domain boundaries and dependency direction.
6. Interface and repository contracts.
7. LangGraph states, nodes and conditional edges.
8. Concurrency and synchronized batching.
9. Event and API contracts.
10. Persistence and migration strategy.
11. Security and trust boundaries.
12. Error handling and recovery.
13. Testing strategy.
14. Acceptance matrix traceability.

Review previous phase receipts and preserve already completed
work.

Approved decisions are mandatory.
Proposed decisions require explicit resolution or escalation.
Deferred decisions must remain outside implementation scope.

Do not write production code.
Do not introduce unnecessary abstractions or dependencies.

STOP AT GATE 1.

Return the design artifact, unresolved decisions and risks.
Wait for explicit architecture approval before planning.
```

---

## 4. Implementation Planning

**Execution:** fresh agent session after Gate 1 approval.

**Skill:** `$plan-feature`

```text
$plan-feature

Create or reconcile the dependency-ordered implementation plan
for the approved Job Automation architecture migration.

Feature slug: architecture-migration

Read:
- AGENTS.md
- prompts/03-plan.md
- docs/features/architecture-migration/research.md
- docs/features/architecture-migration/architecture.md
- docs/project/decision-register.md
- docs/project/acceptance-matrix.md
- Existing plan files and phase receipts.

Verify Gate 1 approval before proceeding.

Inspect previously completed phases and current repository
state. Do not recreate completed work unnecessarily.

Break remaining implementation into small, independently
verifiable phases.

Every phase must define:
- Objective.
- Dependencies and prerequisites.
- Relevant approved decision IDs.
- Acceptance criteria IDs.
- Exact files permitted for modification.
- Files permitted for inspection.
- Relevant standards.
- Implementation requirements.
- Required tests.
- Quality gate commands.
- Expected deliverables.
- Rollback strategy.
- Definition of Done.

Identify shared files and contracts that prevent phases from
being implemented concurrently.

Do not allow parallel agents to modify overlapping files.

Produce or update:

docs/features/architecture-migration/plan/readme.md
docs/features/architecture-migration/plan/phase-N-*.md

Preserve existing PASS receipts. If a completed phase no longer
satisfies its contract, report the regression explicitly.

Do not change production code.
Do not expand the approved architecture.

STOP AT GATE 2.

Return:
- Completed phases.
- Remaining phases.
- Dependency order.
- Proposed parallel execution opportunities.
- Blockers and unresolved decisions.

Wait for explicit implementation plan approval.
```

---

# 5. Implementation

Choose one of the following two execution modes. Do not run both simultaneously against the same working tree.

## 5A. Orchestrated Implementation

**Execution:** one persistent lead orchestrator with fresh specialized agent contexts for implementation and review.

**Skill:** `$implement-feature`

```text
$implement-feature

Act as the Lead Engineering Orchestrator responsible for
completing the approved Job Automation architecture migration.

Feature slug: architecture-migration

MISSION

Execute all remaining approved implementation phases in
dependency order while preserving working functionality,
approved architecture and existing user changes.

Do not redesign the application.

INITIAL CONTEXT

Read:
- AGENTS.md
- INSTRUCTIONS.md
- prompts/04-implement.md
- docs/agentic_workflow.md
- docs/project/decision-register.md
- docs/features/architecture-migration/architecture.md
- docs/features/architecture-migration/plan/readme.md

Inspect existing phase specifications, receipts, git status
and current repository state.

Confirm Gate 1 and Gate 2 approvals.

Do not repeat completed phases unless a verified regression
requires remediation.

AGENT TOPOLOGY

Use repository-local agent definitions:

- Codebase Researcher: read-only investigation.
- Phase Coder: scoped implementation.
- Architecture Reviewer: independent architecture review.
- Security Reviewer: independent security review.
- Gate Runner: deterministic verification.
- Frontend Designer: frontend-specific implementation.

Use the active harness's supported agent invocation mechanism.

Codex:
.codex/agents/*.toml

Canonical definitions:
.agents/agents/*.md

Freebuff CLI:
.agents/*.ts with --trust-agents

Verify actual agent availability before delegation.

If independent agents cannot be spawned, disclose this
limitation. Do not represent inline reviews as independent.

PHASE EXECUTION LOOP

For each remaining phase:

1. Select the next dependency-ready approved phase.

2. Verify that all prerequisite phases have PASS status.

3. Create an isolated Agent Task Packet containing:
   - Phase objective.
   - Exact file ownership.
   - Relevant architecture contracts.
   - Approved decision IDs.
   - Acceptance criteria.
   - Required standards.
   - Required tests.
   - Prohibited changes.
   - Expected deliverables.

4. Delegate implementation to a fresh Phase Coder context.

   Provide only:
   - AGENTS.md.
   - The phase specification.
   - The task packet.
   - Relevant architecture sections.
   - One to three relevant standards.
   - Assigned source and test files.

   Do not inject the entire research history.

5. Require the coder to:
   - Inspect actual source before editing.
   - Preserve reusable existing logic.
   - Implement only the assigned phase.
   - Add or update synthetic offline tests.
   - Avoid unrelated refactoring.
   - Report every changed file and unresolved issue.

6. Run the five mandatory quality gates against the resulting
   repository state.

   Gate 1 — Compilation:
   .venv/bin/python -m compileall -q src tests

   Gate 2 — Functional:
   .venv/bin/python -m pytest -q --tb=short

   Gate 3 — Code quality:
   .venv/bin/ruff check src tests

   Gate 4 — Architecture:
   Invoke arch-reviewer against the actual phase diff.

   Gate 5 — Security:
   Invoke security-reviewer against the actual phase diff.
   Run git status --short and a staged-path privacy audit.

7. For frontend changes, additionally run from frontend/:

   npm run typecheck
   npm run lint
   npm test
   npm run build

8. If any gate fails or is BLOCKED:
   - Do not advance.
   - Return findings to the responsible Phase Coder.
   - Request the smallest corrective change.
   - Re-run the affected checks and the final five-gate
     verification.
   - Escalate unresolved blockers to the user.

9. Verify acceptance coverage for the phase.

10. Record a phase receipt:

    docs/features/architecture-migration/receipts/phase-NN.md

    Include:
    - Implemented requirements.
    - Changed files.
    - Exact commands and exit codes.
    - Independent review verdicts.
    - Acceptance criteria coverage.
    - Remaining limitations.
    - Final PASS/FAIL/BLOCKED status.

11. Update:

    docs/features/architecture-migration/plan/readme.md

12. Continue to the next approved dependency-ready phase
    only after the current phase passes every mandatory gate.

PARALLEL EXECUTION POLICY

Parallelize read-only research and independent reviews.

Parallel implementation is allowed only when the approved
plan explicitly establishes:
- Independent prerequisites.
- Disjoint file ownership.
- Stable shared contracts.
- No conflicting migrations.

Otherwise, implement sequentially.

ORCHESTRATOR RESTRICTIONS

- Stay focused on coordination, delegation and verification.
- Do not silently change approved architecture.
- Do not resolve material proposed decisions without authority.
- Do not weaken tests or quality gates.
- Do not hide baseline failures.
- Do not add external skills or unnecessary dependencies.
- Do not access or expose personal candidate data.
- Do not submit real job applications during development.
- Do not commit or push automatically.
- Do not claim checks or agent reviews that were not executed.

FINAL VERIFICATION

After all approved phases pass, execute:

prompts/05-verify.md

Run integrated quality gates and a synthetic end-to-end
workflow test.

Confirm acceptance-matrix coverage and identify remaining
legacy components.

FINAL REPORT

Return:
- Phase completion matrix.
- Five-gate scorecard.
- Acceptance criteria coverage.
- Changed architectural components.
- Preserved and removed legacy components.
- Regression risks.
- Unresolved blockers.
- Final repository status.

Execute autonomously within the approved implementation plan.
Pause only for material blockers, missing approvals,
unresolved decisions or operations requiring user authorization.
```

## 5B. Single-Phase Implementation

**Execution:** a fresh session for every individual phase.

Replace `PHASE_NUMBER` with the approved phase number.

```text
$implement-feature

Implement ONLY phase PHASE_NUMBER of the approved Job
Automation architecture migration.

Feature slug: architecture-migration

Read:
- AGENTS.md
- prompts/04-implement.md
- docs/features/architecture-migration/plan/readme.md
- The approved specification for phase PHASE_NUMBER.
- Relevant sections of the approved architecture.
- Standards required by the phase.
- Receipts for prerequisite phases.

PRECONDITIONS

1. Confirm the repository root and current branch.
2. Inspect git status and preserve existing user changes.
3. Confirm Gate 1 and Gate 2 approval.
4. Confirm all prerequisite phases have PASS status.
5. Verify that the assigned phase is not already completed.
6. Verify the phase's permitted file ownership.

If a prerequisite or approval is missing, stop and report it.

IMPLEMENTATION

Implement the assigned phase exactly as specified.

- Inspect actual source before changing it.
- Reuse existing functionality where appropriate.
- Follow the approved DDD and Hexagonal boundaries.
- Keep business logic deterministic where required.
- Preserve public contracts unless the phase authorizes
  changing them.
- Modify only permitted source and test files.
- Add or update synthetic offline tests.
- Do not implement subsequent phases.
- Do not introduce unrelated cleanup.
- Do not modify approved architecture or policies.
- Escalate contradictions rather than inventing decisions.

VERIFICATION

Execute:

.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests

Invoke the repository-local architecture and security
reviewers against the actual diff.

Run:

git status --short

Perform the staged-path privacy audit.

For frontend changes, run from frontend/:

npm run typecheck
npm run lint
npm test
npm run build

Correct failures within the assigned phase scope.

Do not weaken tests, filters or architectural rules to
obtain passing results.

If independent reviewers are unavailable, disclose that
limitation and do not fabricate independent verdicts.

DOCUMENTATION

Create or update:

docs/features/architecture-migration/receipts/phase-NN.md

Record:
- Phase objective and completion status.
- Implemented decision IDs.
- Acceptance criteria coverage.
- Changed files.
- Exact verification commands and exit codes.
- Architecture review verdict.
- Security review verdict.
- Existing baseline failures.
- Blockers and limitations.

Update the phase status in:

docs/features/architecture-migration/plan/readme.md

RETURN

Provide a concise implementation summary and five-gate
scorecard.

Do not begin the next phase.
Do not commit or push automatically.

STOP after completing verification and recording the receipt.
```

---

## 6. Final Integrated Verification

**Execution:** fresh verification session after implementation.

**Skill:** `$run-quality-gates`

```text
$run-quality-gates

Perform final integrated verification of the Job Automation
architecture migration.

Read:
- AGENTS.md
- prompts/05-verify.md
- docs/project/decision-register.md
- docs/project/acceptance-matrix.md
- Approved migration architecture.
- Implementation plan and all phase receipts.

Inspect the actual repository and current diff.

Run:
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests

Invoke independent architecture and security reviewers.

Run:
git status --short

Perform the staged-path privacy audit.

Run all frontend quality checks where applicable.

Execute a synthetic offline end-to-end workflow covering:
- Candidate extraction and update.
- SQLite persistence.
- Job discovery and deduplication.
- Matching and ranking.
- Tailoring and document validation.
- Two-worker synchronized batching.
- Human-in-the-Loop interruption and resume.
- Blocker Policy.
- Final submission approval using a mocked employer.
- EventBus and SSE delivery.
- Final reporting.

Verify every applicable acceptance criterion in:

docs/project/acceptance-matrix.md

Classify each criterion:
- PASS
- FAIL
- BLOCKED
- DEFERRED
- NOT APPLICABLE

Provide evidence for every classification.

Do not execute real job submissions.
Do not use personal candidate data.
Do not install browser binaries without approval.
Do not fix defects silently during independent verification.

Record findings in:

docs/features/architecture-migration/verification.md

Return:
- Five-gate scorecard.
- Frontend verification results.
- End-to-end smoke test results.
- Acceptance coverage.
- Architecture conformance.
- Security and privacy findings.
- Remaining defects and legacy components.
- Release readiness verdict.

Do not commit or push automatically.
```

---

# 7. Maintenance Workflows

## 7A. Bug Fix

**Skill:** `$fix-bug`

```text
$fix-bug

Task:
[Describe the defect and expected behavior.]

Read:
- AGENTS.md
- prompts/fix-bug.md
- Relevant owning source files.
- Relevant architectural standard.
- standards/testing-standards.md

Requirements:

1. Confirm the defect from actual source.
2. Identify the root cause using path:line evidence.
3. Create a failing synthetic offline regression test.
4. Implement the smallest fix within the owning boundary.
5. Preserve existing architecture and public contracts.
6. Run all five mandatory quality gates.
7. Run additional frontend checks when applicable.

Do not perform unrelated refactoring.
Do not weaken tests.
Do not commit or push automatically.

Return root cause, changed files, regression test evidence,
five-gate scorecard and unresolved limitations.
```

## 7B. Small Single-Boundary Change

```text
Implement a small, single-boundary change.

Task:
[Exact description of the required change.]

Target:
[Exact source file or module.]

Read AGENTS.md, the target source, the relevant architectural
standard and standards/testing-standards.md.

Requirements:
- Make the smallest necessary change.
- Preserve approved architecture.
- Add a synthetic offline test where appropriate.
- Do not introduce new abstractions without necessity.
- Do not modify unrelated files.
- Run all five mandatory quality gates.

If the task requires changes to architectural contracts or
multiple domain boundaries, stop and route it through the
full Research → Design → Plan → Implement workflow.

Return changed files, tests and five-gate scorecard.

Do not commit or push automatically.
```

## 7C. Frontend Development

**Skill:** `$frontend-design`

```text
$frontend-design

Task:
[Describe the frontend feature or improvement.]

Read:
- AGENTS.md
- prompts/frontend-design.md
- .agents/skills/frontend-design/SKILL.md
- frontend/DESIGN.md
- standards/frontend-contracts.md
- Relevant approved API and SSE contracts.
- Assigned frontend source files.

Preserve:
- Existing dark burgundy pixel-inspired design identity.
- Consistent typography and spacing.
- Minimal iconography.
- Accessibility.
- Responsive behavior.
- Backend as the authoritative source of state.
- Manual final submission review.
- Existing REST and SSE contracts.

Do not redesign unrelated components.
Do not introduce frontend business logic that belongs
in the backend.

From frontend/, execute:

npm run typecheck
npm run lint
npm test
npm run build

Run the five backend quality gates as well.

Inspect desktop and mobile rendering where available.

Return:
- Changed components.
- Design decisions.
- Accessibility findings.
- Visual evidence where available.
- Frontend verification results.
- Five-gate scorecard.
- Known limitations.

Do not claim visual verification if rendering was not inspected.
Do not commit or push automatically.
```

---

# 8. Universal Development Policies

These policies apply to every execution mode.

## Authority and Context

- AGENTS.md is the always-loaded entry point.
- Approved project decisions are mandatory.
- Proposed decisions require explicit resolution.
- Deferred work must not be implemented prematurely.
- Actual source code establishes current behavior.
- Approved architecture establishes target behavior.
- Use progressive context loading.
- Never install external skills to compensate for unsupported local commands.

## Agent Execution

If a native skill invocation is unavailable, locate the repository-local skill and execute its canonical prompt.

Do not claim that a specialized agent was spawned unless the active harness supports it and the invocation actually occurred.

Freebuff Desktop inline reviews must be identified as inline rather than independent.

## Quality Gates

Every implementation task must pass:

| Gate | Requirement |
|---|---|
| 1 | Python compilation |
| 2 | Offline functional tests |
| 3 | Ruff |
| 4 | Architecture review |
| 5 | Security review and Git privacy audit |

Frontend changes additionally require typecheck, lint, tests and build.

Existing CI covers Ruff and pytest on Python 3.11/3.12. It must not be represented as covering all five gates.

## Development Restrictions

- No production code changes during Research, Design or Plan.
- No implementation without approved design and plan.
- No advancement on failed or blocked gates.
- No unrelated refactoring.
- No overlapping parallel file modifications.
- No real employer submissions during testing.
- No private runtime data in Git.
- No fabricated test results or review evidence.
- No automatic commits or pushes.

## Documentation Authority

| Document | Responsibility |
|---|---|
| `AGENTS.md` | Agent entry point |
| `INSTRUCTIONS.md` | Execution instructions |
| `docs/project/decision-register.md` | Decision authority |
| `docs/project/product.md` | Product definition |
| `docs/project/architecture.md` | Target architecture |
| `docs/project/workflows.md` | Runtime orchestration |
| `docs/project/persistence.md` | Storage contracts |
| `docs/project/matching-tailoring.md` | Matching and generation policies |
| `docs/project/security-blockers.md` | Security and autonomy |
| `docs/project/api-events.md` | REST, SSE and EventBus |
| `docs/project/testing-benchmark.md` | Testing and benchmarking |
| `docs/project/acceptance-matrix.md` | Requirements traceability |
| `docs/project/demo-command-map.md` | Stage invocations |
| `docs/agentic_workflow.md` | Agent roles and engineering workflow |
| `docs/features/architecture-migration/` | Migration execution artifacts |
| `docs/architecture.md` | Legacy architecture evidence |

## Definition of Done

A phase is complete only when its approved scope is implemented, acceptance criteria are verified, mandatory gates pass, review evidence is recorded, and no unresolved blocker prevents progression.