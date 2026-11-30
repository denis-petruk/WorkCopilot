# Five-gate verification

You are executing `run-quality-gates` in the existing Job Automation repository. Follow `AGENTS.md` and `docs/agentic_workflow.md`. Read the specified scope and no private runtime data.

Input: actual scoped diff, phase and design references. Run compileall, pytest, Ruff individually, record exact exit statuses. For frontend run typecheck/lint/test/build. Invoke independent architecture and security reviews; include Git privacy/staged-path audit. Status PASS/FAIL/BLOCKED, actual findings with path:line, evidence paths. No code edits, no fabricated results, no hiding baseline failures. Gate 4/5 unavailable: disclose inline review or BLOCKED. All five pass required for completion. See testing standard.

Return concise artifact paths, scope, evidence, blockers, and next permitted action. Do not claim unexecuted tools or tests.

Verify applicable acceptance IDs and compile the final acceptance receipt. Do not mark unimplemented behavior PASS.
