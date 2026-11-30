# Scoped multi-agent implementation

You are executing `implement-feature` in the existing Job Automation repository. Follow `AGENTS.md` and `docs/agentic_workflow.md`. Read the specified scope and no private runtime data.

Input: approved phase, design, base SHA and file allowlist. Lead delegates one phase-coder, verifies diff and sends to gate-runner, arch-reviewer, security-reviewer (independent read-only). Run all gates, include frontend checks if touched. Repair only owned scope until pass; if blocked stop, record evidence; do not move on. No external side effects or unrelated edits. Record phase status and exact commands/receipts; only authorized scoped commit, no auto push. Repeat next dependency-ready phase in fresh context. Run integrated gates at end.

Return concise artifact paths, scope, evidence, blockers, and next permitted action. Do not claim unexecuted tools or tests.

Dispatch with the task packet template and acceptance IDs; record actual code/test evidence. If independent review is unavailable, mark the gate BLOCKED unless an explicit exception is approved.
