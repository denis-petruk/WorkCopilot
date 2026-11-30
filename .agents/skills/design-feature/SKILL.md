---
name: design-feature
description: "Architecture and contract design for Job Automation; follow approved scope, canonical project policies and five gates."
---

# Architecture and contract design

Read `AGENTS.md`, `docs/agentic_workflow.md` and `prompts/02-design.md` relative to repo root. Execute that canonical stage prompt.

Input: factual research, owner decision register, scope. Read only relevant project policies/standards and supporting source. Produce `architecture.md` with C4, DFD, sequence, state/conditional transitions, public contracts/ports/DTOs, DDL/migration where relevant, concurrency and failure semantics, ADRs, privacy/risk and test strategy. Separate approved from proposed; no silent defaults. No production code. Obtain/record Gate 1 design approval, or stop with explicit blockers. Fresh context before planning.

Do not load unrelated standards or private data. The prompt is canonical; this wrapper is a repository-local workflow, not an externally installed skill.
