# Agentic development workflow — context engineering

> **Status:** installed by the Mission 0 reconciliation on 2026-11-29. This workflow is canonical for agent work. The working code is still the legacy implementation described in [`architecture.md`](architecture.md); migration proceeds through `docs/features/architecture-migration/` and requires both human gates.

## Roles and constraints
Development agents are distinct from the two runtime Application Workers. The lead/orchestrator owns task routing, dependencies, approvals and evidence. Researcher is read-only. Designer and planner are stage roles run in separate contexts (use lead or a specialist; docs-only). Phase coder owns one approved phase. Gate runner executes commands without edits. Architecture and security reviewers are independent read-only checks. Frontend designer owns scoped UI changes and accessibility. Use smaller capable models for factual scanning/checks and stronger models for design/review when available; never claim a model or agent spawned without evidence. No skill installation. Existing client registrations must be verified before use.

## Pipeline
```mermaid
flowchart TD
 R[Research: factual evidence] --> D[Design: contracts / C4 / DFD / sequence / ADR]
 D --> G1{Design approved?}
 G1 -->|no| D
 G1 -->|yes| P[Plan: small ordered phases]
 P --> G2{Plan approved?}
 G2 -->|no| P
 G2 -->|yes| I[Implement one phase]
 I --> G3[Compile / pytest / Ruff]
 G3 --> AR[Architecture and security reviews]
 AR --> V{All five gates PASS?}
 V -->|no| I
 V -->|yes| H[Record evidence and checkpoint]
 H --> N{More phases?}
 N -->|yes| I
 N -->|no| F[Integrated verification and handoff]
```
1. **Research:** inspect actual checkout and safe paths only; parallel fact slices; exact paths, line anchors, signatures, test coverage, dependencies and uncertainties. No design recommendations, no source edits. Save `docs/features/<slug>/research.md`; start fresh stage context.
2. **Design:** compare research with owner decision register; document scope, as-is/to-be, contracts, C4, DFD, sequence, state/transition tables, concurrency, ADR, migration, risk/security/test strategy. Write only `architecture.md` and ADRs. Gate 1: human design approval or explicit prior scope authorization recorded; unresolved policy must be escalated. Do not infer blanket approval from approved product decisions.
3. **Plan:** approved design -> `plan/readme.md` dependency DAG, individually small runnable phases and `phase-N-*.md` files. Exact owned/create/modify/delete files, allowed imports, existing behavior preserved, synthetic tests, verification commands, rollback and acceptance. Gate 2: human plan approval or explicitly delegated approval recorded. No production edits.
4. **Implement:** fresh coder context for one phase, no sibling phase reads unless dependency needs context. Lead may run non-overlapping independent phases in separate worktrees with explicit integration plan, otherwise sequential. Coder tests and returns receipt. Gate runner reruns commands; independent arch/security reviewers inspect actual diff. Repair same phase if any failure; bounded attempts, escalate repeated blocker. Do not proceed on FAIL/BLOCKED. Record exact evidence, then optionally task-scoped local commit if authorized. Recheck integrated branch after combining work.
5. **Verify/handoff:** five gates against final integrated diff; smoke test with synthetic fake ATS, no external side effects. Record status, deviations, outstanding work and exact startup commands verified locally. Never push automatically. Docs and plans live with code.

## Fast tracks
Bug: establish violated contract, reproduce failing offline test, minimal fix, five gates. Multi-boundary fix routes to full design. Small task: explicit one/two-file scope and relevant standards; tests + five gates. UI: read `frontend/DESIGN.md` and frontend contract; no backend drift; full pipeline if API/schema changes. Docs-only setup is not implementation and may edit docs/config only under explicit scope; still verify links, rules and existing deterministic checks if available.

## Context packet and evidence
Lead passes feature slug, current branch/base commit, exact phase path, approved design sections, 1–3 standards, file allowlist, acceptance cases, permissions, dependencies, and known blockers. Do not send raw data or entire repo. Research receipts cite path:line, coder lists touched files/tests, reviewers cite actual findings and verdict, gate runner lists each command/status. Compact output is desirable, but never hide essential blockers for token limits. Durable docs are canonical; no chat-only design decisions. Fresh contexts after research/design/plan and per phase. Use `INSTRUCTIONS.md` for native invocation commands.

## Decision coverage gate
Each phase must list approved decision IDs and relevant acceptance IDs from `docs/project/acceptance-matrix.md`, using `docs/templates/agent-task-packet.md`. Research records as-is coverage; design maps contracts; plan assigns evidence; implementation/verification records actual paths and verdicts. Final receipt accounts for all approved IDs. Inline reviews cannot be represented as independent; if independent review is unavailable, report BLOCKED unless the owner explicitly approves an exception.
