---
name: fix-bug
description: Fix one defect in WorkCopilot, starting from a failing test. Use for bug reports, failing runs, run-diary issue entries and rows in docs/known-issues.md.
---

# Fix a bug

1. Reproduce it with a test that fails for the reported reason, using synthetic data and no live calls. If you cannot reproduce it offline, say so and report what a live run would need to show; do not fix a guess.
2. Fix the cause. A guard that only hides the symptom, or parks a posting that should succeed, is a partial fix: label it that way.
3. Run the full checks from CLAUDE.md.
4. Get the same review as the `ticket` skill: a fresh Opus agent at high effort that sees the diff and the expected behavior, not your explanation.
5. Open a draft PR.

## Known-issues rows

The rules are at the top of [docs/known-issues.md](../../../docs/known-issues.md). Set the fix column to a one-line summary and the commit, and the status to `fixed in code, live check pending`. Remove the row only after a live run confirms the fix, because passing tests have not been proof that the live model or site behaves. A partial fix stays `open`.

A live run needs the owner's explicit yes; use the `live-eval` skill.
