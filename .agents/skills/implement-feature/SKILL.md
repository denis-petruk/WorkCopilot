---
name: implement-feature
description: "Scoped multi-agent implementation for Job Automation; follow approved scope, canonical project policies and five gates."
---

# Scoped multi-agent implementation

Read `AGENTS.md`, `docs/agentic_workflow.md` and `prompts/04-implement.md` relative to repo root. Execute that canonical stage prompt.

Input: approved phase, design, base SHA and file allowlist. Lead delegates one phase-coder, verifies diff and sends to gate-runner, arch-reviewer, security-reviewer (independent read-only). Run all gates, include frontend checks if touched. Repair only owned scope until pass; if blocked stop, record evidence; do not move on. No external side effects or unrelated edits. Record phase status and exact commands/receipts; only authorized scoped commit, no auto push. Repeat next dependency-ready phase in fresh context. Run integrated gates at end.

Do not load unrelated standards or private data. The prompt is canonical; this wrapper is a repository-local workflow, not an externally installed skill.
