# `job_automation` Documentation Hub

> **Updated:** 2026-12-15 (`stage-36-site-login-and-mcp-mail` / Stage 36b + Live Owner Run 3)
> **Status:** **1,564 offline tests passing · 7/7 offline benchmark suites PASS · `ruff` & strict `mypy` clean** · Live end-to-end blockers from Run 3 (`R3-F1`–`R3-F23`) queued for Stages 37–41.

`job_automation` is a local-first Python 3.13 terminal application that ingests a résumé once, searches postings locally via JobSpy, matches deterministically, tailors grounded 1-page PDFs with a local Ollama model, and assists with ATS forms under strict human approval gates (`SubmissionGate`, `--no-submit`, CAPTCHA human pause, zero cloud LLM calls).

---

## 5-Minute Reading Paths (Start Here)

- **New Contributor / Fixing Run-3 Bugs:**
  1. [project-status.md](./project-status.md) — live Run-3 status, Mermaid failure-cascade diagram, impact matrix, and 5 solutions per open defect (`R3-F1`–`R3-F23`).
  2. [architecture.md](./architecture.md) — hexagonal package boundaries, C4 diagram, and LangGraph import rules.
  3. [decisions.md#0-current-active-decisions-summary-2026-12-15](./decisions.md#0-current-active-decisions-summary-2026-12-15) — concise summary of active rules and Run-3 recovery decisions.
  4. [demo-command-map.md](./demo-command-map.md) — exact offline verification (`compileall`, `pytest`, `ruff`, `mypy`, `bench all`).

- **Operator / Running Locally:**
  1. [../README.md](../README.md) — installation, `.env` setup, and interactive/CLI quickstart.
  2. [runbook.md](./runbook.md) — CAPTCHA pauses, form errors, parked postings, `run --resume`, and safe read-only DB inspection.
  3. [workflow.md](./workflow.md) — terminal commands, compiled LangGraph `run_graph` transitions, and matching/tailoring rules.
  4. [known-issues.md](./known-issues.md) — master defect backlog (`F*`, `R2-*`, `CR1-*`, `R3-*`).

- **Reviewer / Security & Quality Audit:**
  1. [security.md](./security.md) — hard-PII exclusion, `SubmissionGate`, opaque `SecretVault` Keychain/MCP boundaries, 3-level field matrix.
  2. [testing-benchmarks.md](./testing-benchmarks.md) — TDD discipline, G1–G5 gates, and benchmark metrics.
  3. [development-process.md](./development-process.md) — ticket → research → design → plan → TDD → review → docs-sync flow.

---

## Complete Document Index

### Overview & Current State
| File | What it covers | Audience |
|---|---|---|
| [project-status.md](./project-status.md) | **Single-stop current status**: verified vs. broken matrix, Mermaid failure & JD cascade diagrams, impact matrix, 5 solutions per Run-3 finding, Run-4 exit criteria | Everyone |
| [product.md](./product.md) | Normative capabilities, active state vs. approved target, candidate lifecycle (`RI-D01`–`RI-D15`), Responsible AI frame | Everyone |
| [architecture.md](./architecture.md) | Bounded contexts, C4 container diagram, package layout, JD chunking context shaping, hexagonal rules | Developers, Reviewers |
| [workflow.md](./workflow.md) | Interactive terminal app, CLI flags, compiled `run_graph` + Auth/Form diagrams, matching & tailoring policy | Developers, Operators |

### Operation, Testing & Prompts
| File | What it covers | Audience |
|---|---|---|
| [runbook.md](./runbook.md) | Operator checks status, CAPTCHA pause, parked jobs, `run --resume`, safe read-only SQLite dump | Operators |
| [demo-command-map.md](./demo-command-map.md) | Exact G1–G3 offline commands, `pytest exit 5` rule, and CLI help surfaces | Everyone |
| [testing-benchmarks.md](./testing-benchmarks.md) | G1–G5 quality gates, strict TDD rules, prompt/suite table, and benchmark thresholds | Developers, Reviewers |
| [prompts.md](./prompts.md) | Registry of all `*_VERSION` prompt constants (AST-checked by `test_prompt_registry.py`) | Developers |

### Contracts, Security & Data
| File | What it covers | Audience |
|---|---|---|
| [decisions.md](./decisions.md) | **Active decisions summary (§0)** + full decision register (`A01`–`A25`, §6–§17) | Everyone |
| [security.md](./security.md) | Policy matrix, hard-PII & `SubmissionGate` invariants, Keychain/MCP opaque handles, 3-level field matrix | Security, Developers |
| [persistence.md](./persistence.md) | Storage tiers (`application.db`, `run-state.db`, private files, macOS Keychain), CAS, migrations `0001`–`0006` | Developers |
| [acceptance-matrix.md](./acceptance-matrix.md) | Normative verification obligations (`AC01`–`AC49`) mapping decisions to test expectations | Reviewers |
| [api-events.md](./api-events.md) | Status of optional REST/SSE API and desktop shell (not planned; terminal app only) | Developers |

### Backlog & History
| File | What it covers | Audience |
|---|---|---|
| [known-issues.md](./known-issues.md) | Master defect table (`F1`–`F48`, `R2-F1`–`R2-F18`, `CR1-1`–`CR1-12`, `R3-F1`–`R3-F23`) and deferred `BlockerPolicy` | Everyone |
| [history.md](./history.md) | Summary of Stages 01–36 and Run 1–3 audits | Developers |
| [development-process.md](./development-process.md) | Owner / Author / Reviewer roles and step-by-step delivery workflow | Contributors |
| [source-notes.md](./source-notes.md) | Verification boundaries and offline vs. live evidence limits | Reviewers |
