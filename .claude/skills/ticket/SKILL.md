---
name: ticket
description: Deliver one ticket from the README roadmap or docs/known-issues.md, from a short plan to a draft PR. Use when asked to do, build or continue a ticket. For a single defect, use fix-bug.
---

# Deliver one ticket

One ticket, one branch, one draft PR. Keep the plan and findings in the conversation and the PR description; write no per-stage files, because they go stale and cost more to read than the code.

## Plan

Read the ticket's roadmap row or known-issues rows and the code it touches. State a short plan:

- **Outcome:** what the user can do or observe afterwards.
- **Scope:** what changes, and what is deliberately left out.
- **Tests:** the behaviors that will be tested, including the failure cases.
- **Risks:** which safety boundaries, caches, stored data or live behaviors it can affect.

Then carry on. Pause for the owner only when the work would change the ticket's scope or a safety boundary in CLAUDE.md, or would spend money or send data to a live service.

## Build

Write the test first and see it fail for the expected reason, then implement. Run the full checks from CLAUDE.md, not only the new test. Update the docs the change makes wrong.

## Models

The goal is to spend the strongest model where a mistake is costly.

| Work | Model and effort |
| --- | --- |
| Core ticket work, in one session so context is not rebuilt | Opus, medium |
| Small, well-defined changes and wide reading | Sonnet, medium |
| Rechecking a safety claim against the code | Sonnet, high |
| Final review | a fresh Opus agent, high |

If the tool cannot set a model or effort, say which was used instead.

## Review

Ask one fresh agent to review. Give it the diff (including new files) and the desired outcome, not your reasoning or your view of the risks, so it does not inherit your blind spots. Ask it to report bugs, broken boundaries and missing tests with file and line. Verify each finding before acting on it, fix the real ones, rerun the checks, and say which findings you rejected and why.

## Draft PR

Open a draft PR with the outcome, what was tested, the review result, and what still needs a live check. Leave merging to the owner.
