# Development Process

> **Scope / Area:** How a change moves from idea to merged work, by role (owner, author, reviewer)
> **Owner:** `app maintainer`
> **Current Links:** [README.md](../README.md) · [project-status.md](./project-status.md) · [testing-benchmarks.md](./testing-benchmarks.md) · [decisions.md](./decisions.md) · [history.md](./history.md)

Roles are described by responsibility, not by tool.

## 1. Roles

- **Owner:** sets the desired outcome, approves design and plan, decides scope trade-offs, and approves each merge.
- **Author:** researches, designs, plans, implements test-first, runs the gates, and syncs the docs.
- **Reviewer:** reviews the change independently of the author, against the plan and the rules in this repository.

## 2. Flow

1. **Ticket:** the owner records the desired outcome and the acceptance criteria.
2. **Research:** the author records the facts the change depends on, with evidence from the code and the docs.
3. **Design:** the author records the contracts, the failure and rollback behaviour, and the test plan. The owner approves the design.
4. **Plan:** the author splits the design into small steps, each with its files and its tests. The owner approves the plan.
5. **Test-first implementation:** for each step the author writes the failing test first, confirms it fails for the right reason, and only then writes the production code.
6. **Gates G1–G5:** the author runs the compile check (G1), the full offline test suite (G2), lint and strict type checks (G3), the independent review (G4), and the quality check of the tests and docs (G5). A failing gate blocks the change.
7. **Independent review:** a reviewer who did not write the change reviews it against the plan and the gates.
8. **Merge:** the change is merged only after the owner approves it.
9. **Docs sync:** the author updates the affected docs in the same change, and removes any statement that the change made untrue.
10. **History row:** each benchmark run that updates the docs appends one row to the benchmark history, with the ticket and the commit.

## 3. Rules

- Tests are never edited, skipped, or marked as expected failures to make a gate pass.
- Live services, private data and credentials are never needed to run the offline gates.
- Docs never name tools or vendors that the reader does not need, and never contain private data.
