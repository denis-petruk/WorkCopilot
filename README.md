# WorkCopilot (`job_automation`)

Local-first job application automation built with a **hexagonal, domain-first modular monolith**, structured local LLM inference via Ollama, deterministic matching and 1-page PDF rendering, human-gated Patchright form filling (driving the installed Google Chrome), owner-only JSONL LLM tracing, and per-stage offline/live benchmarks with `pandas`-generated charts.

> **1,564 offline tests passing · 7/7 benchmark stages PASS · Python 3.13 · Strict `mypy` & `ruff` clean · Zero cloud data leaks**

**Start at [`docs/project-status.md`](docs/project-status.md)** for the live Run-3 status, end-to-end failure cascade diagram, root causes (`R3-F1`–`R3-F23`), and recovery roadmap, or jump to the [Documentation Index & Reading Paths](#documentation-index--5-minute-reading-paths) below.

Everything runs locally on your machine: résumé files, SQLite database, tailored PDFs, browser profile, and LLM traces stay inside your private data directory (`0o700` / `0o600`).

---

## Benchmark Snapshot (Generated via `pandas`)

Every pipeline stage is evaluated on separate **tuning** and **held-out** splits. Running `python -m job_automation bench all --update-docs` writes `benchmarks/<suite>/results.json`, aggregates metrics in a `pandas.DataFrame`, exports [`benchmarks/metrics_latest.csv`](benchmarks/metrics_latest.csv), appends one row per suite to [`benchmarks/history.csv`](benchmarks/history.csv), and refreshes the charts and [`benchmarks/README.md`](benchmarks/README.md):

![All benchmark suites at a glance](benchmarks/charts/overview.svg)

Per-suite charts (case-by-case pass/fail, accuracy vs. pass threshold, determinism, calls/item, p50): `benchmarks/charts/<suite>.svg`, drawn by `src/job_automation/benchmarks/charts.py` from `benchmarks/<suite>/results.json`. Re-draw without running suites: `python -m job_automation bench charts`.

---

## Quick Start

Requires Python 3.11+ (tested on 3.13) and [uv](https://docs.astral.sh/uv/) (or a standard `.venv`).

```bash
uv sync --locked --extra test --extra browser
cp .env.example .env
```

Set `MODEL_FORM` in `.env` before any form-on run (see [runbook operator checks](docs/runbook.md#operator-checks)). A `run` with forms on exits 2 with `config:model_form_unset` before any search when `MODEL_FORM` is empty; `--no-form` does not need it.

### Interactive Terminal App (Recommended)

Launch the single-file terminal app with no arguments:

```bash
.venv/bin/python -m job_automation
```

From one screen you can:
1. **Load / replace résumé** (PDF, DOCX, TXT, MD — drag-and-drop paths supported; immediately ready to run).
2. **View / quick-edit profile** (human-readable summary, contact details, and country work authorizations).
3. **Run job search & tailoring** (remembers your last title and location; stop after PDF generation or continue into the browser form stage). During an interactive run, a form that asks for pronouns prompts once; the answer is saved to your profile and is not asked again.
4. **Run benchmarks** (all stages or one stage, offline or `--live` with Ollama; updates [`benchmarks/README.md`](benchmarks/README.md), CSV metrics, and SVG charts).
5. **Inspect LLM traces** (recent calls, models, prompt versions, token counts, latency, and errors).
6. **Settings & DB reset** (toggle document review / final submission review, or archive `application.db` for a clean start).

### Direct One-Step CLI

```bash
# Load a résumé (immediately ready for search & tailoring)
.venv/bin/python -m job_automation load /path/to/resume.pdf

# Run bounded pipeline (JobSpy -> JD extraction -> matching -> 1-page PDF résumé & cover letter)
.venv/bin/python -m job_automation run --title "Junior AI Developer" --location CA --no-form

# Each posting prints its form site (greenhouse, lever, indeed, external:<host>, ...).
# Restrict tailoring to one site kind, and stop before the final submit:
.venv/bin/python -m job_automation run --title "FullStack Developer" --location "Toronto, ON, CA" --form-site greenhouse --no-submit
RUN_FORM_SITES=greenhouse .venv/bin/python -m job_automation run --title "FullStack Developer" --location "Toronto, ON, CA" --no-submit

# Stop a run with Ctrl-C at a form pause, then continue it from its checkpoint
# (the latest unfinished run, or a named RUN_ID); no search is repeated
.venv/bin/python -m job_automation run --resume
.venv/bin/python -m job_automation run --resume run-20261212T192839222395Z

# Inspect the last 25 LLM trace events
.venv/bin/python -m job_automation traces 25

# Run all 7 benchmark stages and update docs + pandas charts + CSV
.venv/bin/python -m job_automation bench all --update-docs

# Archive application.db and start fresh
.venv/bin/python -m job_automation reset --yes
```

---

## Architecture & Project Layout

Domain packages (`candidate`, `skills`, `jobs`, `tailoring`, `forms`, `resolve`) are pure Python + Pydantic with **zero** database, HTTP, Patchright, JobSpy, or Ollama imports. All I/O lives in `infrastructure/` and is wired in `entrypoints/bootstrap.py`. Import direction is enforced in CI by [`tests/architecture/test_import_boundaries.py`](tests/architecture/test_import_boundaries.py).

```text
job_automation/
├── CHANGELOG.md                 # Chronological "what & why" engineering change log
├── src/job_automation/
│   ├── __main__.py              # `python -m job_automation` -> entrypoints.app.main
│   ├── entrypoints/             # app.py (the single parser: terminal app, intake, search, run, bench),
│   │                            #   _intake.py / _job_search.py (command handlers), bootstrap.py (composition root),
│   │                            #   config.py (validated AppSettings: .env + JOB_AGENT_* overrides)
│   ├── candidate/               # domain/ (aggregate, PII scrubbing, extraction rules), application/, ports.py
│   ├── skills/                  # domain/ (catalog, relation graph, resolver), application/, ports.py
│   ├── jobs/                    # domain/ (models, policies), application/ (search service, bounded pipeline), ports.py
│   ├── tailoring/               # domain/ (evidence selection, deterministic checks), application/, ports.py
│   ├── forms/                   # domain/ (field rules, page model), application/ (forms, accounts, submission gate)
│   ├── resolve/                 # domain/ (gap ranking, value types), application/ (parked-posting resolution), ports.py
│   ├── shared/                  # Errors, typed IDs, LLMPort contract, TraceEvent schema
│   ├── benchmarks/              # `bench` runner, typed benchmark suites + pandas SVG chart & CSV reporter
│   ├── infrastructure/
│       ├── llm/                 # Single Ollama adapter + prompt modules (resume, jobs, tailor, forms)
│       ├── storage/             # SQLite WAL + forward migrations (0001..0004), atomic file repos
│       ├── documents/           # PDF/DOCX/TXT/MD decoder & deterministic 1-page Times PDF writer
│       ├── browser/             # Patchright JD reader (installed Chrome, persistent profile) & windowed ATS form controller
│       ├── search/              # Process-isolated JobSpy lookup with coverage & PII guard; employer text fetch
│       ├── mail/                # MCP mail adapter (stdio/HTTP JSON-RPC 2.0) + IMAP fallback for verification/login codes
│       ├── secrets/             # OS Keychain secret storage
│       ├── locking/             # Native advisory locks shared by every process using one app-data root
│       ├── plain_text.py        # Plain text from untrusted HTML/markup (hidden blocks, tags, control chars dropped)
│       └── tracing/             # Owner-only JSONL trace sink & TracingLLMPort
│   └── orchestration/           # LangGraph run graph (`run_graph.py`, `run_edges.py`) & bounded form tool loop (`form_graph.py`)
├── benchmarks/
│   ├── README.md                # Auto-updated metrics snapshot, charts & prompt revision history
│   ├── metrics_latest.csv       # Pandas-exported latest benchmark metrics
│   ├── history.csv              # Append-only: one row per suite run with --update-docs
│   ├── charts/                  # overview.svg + one <suite>.svg per suite (from results.json)
│   ├── 02-match/ .. 11-pipeline/    # Data only: tuning & held-out cases + results.json (16-extraction is synthetic: results.json only)
└── tests/                       # offline tests mirroring src: unit/, infrastructure/, entrypoints/, integration/, architecture/, benchmarks/, support/
```

---

## Development Stages & Engineering Highlights

| Stage | Capability | Verification |
|---|---|---|
| **Stage 1 — Résumé Intake** | Privacy-first local PII scrubbing before LLM calls, single-call structured extraction (`resume-extraction-v11`), deterministic validation & `v1→v2→v3` migration, SQLite WAL + CAS storage | [`test_intake_workflow.py`](tests/integration/test_intake_workflow.py), [`test_candidate_storage.py`](tests/infrastructure/storage/test_candidate_storage.py) |
| **Stage 2 — Skill Graph & Resolver** | Industry-neutral skill catalog with aliases and cycle-free directed relations (`equivalent_to`, `implies`, `related_to`); pure interval-union experience calculator | [`test_skill_resolver.py`](tests/unit/skills/test_skill_resolver.py) |
| **Stage 3 — Job Search & Requirements** | Process-isolated JobSpy discovery, `OD-25` deduplication, pre-LLM filtering, heading-based JD chunking, verbatim-evidence requirement extraction (`job-model-extract-v7`) | [`test_job_search_workflow.py`](tests/unit/jobs/test_job_search_workflow.py), `bench 02-match`, `bench 16-extraction` |
| **Stage 4 — Grounded Tailoring & PDFs** | Confirmed-evidence selection, 1 writer call for résumé + cover letter (`tailoring-draft-v4`), document gate, Python-rendered headers/dates/employers, deterministic 1-page Times PDF output (`reportlab`) | [`test_tailoring_service_draft_review_and_handoff.py`](tests/unit/tailoring/test_tailoring_service_draft_review_and_handoff.py), [`test_pdf_writer.py`](tests/infrastructure/documents/test_pdf_writer.py), `bench 03-tailor` |
| **Stage 5 — Forms, Auth & Human-Gated Submit** | Windowed Patchright ATS filling (`form-answers-v3` + bounded `LangGraphFormToolLoop` `form-tool-v1` + `form-open-writer-v1`), Keychain-backed site accounts, MCP/IMAP email codes (`FallbackMailPort`), CAPTCHA pause, mandatory human final review (`SubmissionGate`, `--no-submit`) | [`test_form_service_fill_pause_and_gate.py`](tests/unit/forms/test_form_service_fill_pause_and_gate.py), [`test_run_login_and_forms.py`](tests/integration/test_run_login_and_forms.py), `bench 04-forms` |
| **Stage 6 — Parked Resolution** (wired into `run` through the run graph's resolve step, stage 31) | Re-routing of parked postings after clarifying work authorization or missing fields, plus gap-ranked skill recommendations | [`test_parked_posting_resolution.py`](tests/unit/resolve/test_parked_posting_resolution.py), `bench 05-resolve` |
| **Stage 7 — Bounded Pipeline, Tracing & Analytics** | End-to-end bounded `run` pipeline, owner-only JSONL LLM traces (`<app_data_root>/traces/`), single-file terminal app, and `pandas`-generated benchmark charts | [`test_run_pipeline.py`](tests/integration/test_run_pipeline.py), [`test_terminal_app.py`](tests/entrypoints/test_terminal_app.py), [`test_benchmark_charts.py`](tests/benchmarks/test_benchmark_charts.py) |
| **Stage 31 — Run Graph** | The whole `run` is one LangGraph graph with interrupts (CAPTCHA, document review, final review, resolve), `SqliteSaver` resume (`run --resume`), outcomes `applied`/`parked`/`failed` (migration `0006`), a submit ledger, sha256 document checks, and up to `RUN_MAX_POSTINGS` ranked postings per run (default 3, capped at 5) | [`test_run_resume_command.py`](tests/entrypoints/test_run_resume_command.py), `bench 11-pipeline`, `bench 07-run` |
| **Stages 33–36 — Form, Auth & Hybrid Workflow** | Stable per-document field IDs, `aria-labelledby` labels, custom `react-select` combobox probing, whole-page answers with profile validation, `--form-site` / `--no-submit`, visible-only multi-step auth, Keychain registration, MCP mail + IMAP verification, and open-writer tool loop | [`test_form_graph.py`](tests/unit/orchestration/test_form_graph.py), [`test_mcp_mail.py`](tests/infrastructure/mail/test_mcp_mail.py), `bench 04-forms`, `bench 07-run` |

---

## Engineering Discipline (TDD & Documentation-per-Change)

1. **Strict Test-First (TDD)**: Every new capability and bug fix begins with a failing test that encodes the real behavioral contract. Tests are never weakened, skipped, or retrofitted just to make an implementation pass.
2. **Deterministic First, Measured LLM Calls**: Python rules, schemas, and lookups decide first; every model call has a versioned prompt, a fixed per-item call budget, and a held-out benchmark gate.
3. **Document Every Change (What & Why)**: Every non-trivial change updates [`CHANGELOG.md`](CHANGELOG.md) with what changed, why it was made, and how it was verified, and refreshes [`benchmarks/README.md`](benchmarks/README.md) + SVG charts whenever prompts or benchmarked stages change.

---

## LLM Tracing & Privacy Controls

- **Metadata-only JSONL traces** are written to `<app_data_root>/traces/YYYY-MM-DD.jsonl` (`0o600`, toggle with `JOB_AGENT_TRACE=true|false`) recording timestamps, workflow/node, model tag, `prompt_id`/`prompt_version`, token counts, latency, and error codes.
- **Local PII scrubbing** removes email, phone, street/postal address, and sensitive identifiers before résumé text reaches the local model.
- **Cross-process safety** via private advisory locks (`SerializedLLMPort`, `AsyncSearchLease`) and atomic `0o600` file writes (`mkstemp` + `fsync` + `os.replace`).

---

## Roadmap (Next Planned Work)

- **Run-3 recovery (Stages 37–41):** Live Owner Run 3 uncovered cascading intake, matching, tailoring, PDF, and external-ATS form defects (`R3-F1`–`R3-F23`). See [`docs/project-status.md`](docs/project-status.md) and [`docs/known-issues.md`](docs/known-issues.md) for full impact analysis and solutions.
- **Stage 23 live sweeps & Run-4 gate:** Re-run `--live` sweeps and end-to-end Greenhouse/external form checks once Stages 37–41 land.
- **Stage 42 & `BlockerPolicy`:** Benchmark history hygiene and video/payment/ID blocker rules (`docs/security.md`).

## Documentation Index & 5-Minute Reading Paths

### Reading Paths by Role

- **New Contributor / Fixing Run-3 Bugs:**
  1. [docs/project-status.md](docs/project-status.md) — live Run-3 status, Mermaid failure-cascade diagram, impact matrix, and 5 solutions per open defect (`R3-F1`–`R3-F23`).
  2. [docs/architecture.md](docs/architecture.md) — hexagonal package boundaries, C4 diagram, and LangGraph import rules.
  3. [docs/decisions.md (§0)](docs/decisions.md#0-current-active-decisions-summary-2026-12-15) — concise summary of active rules and Run-3 recovery decisions.
  4. [docs/demo-command-map.md](docs/demo-command-map.md) — exact offline verification (`compileall`, `pytest`, `ruff`, `mypy`, `bench all`).

- **Operator / Running Locally:**
  1. [Quick Start](#quick-start) above — installation, `.env` setup, and interactive/CLI usage.
  2. [docs/runbook.md](docs/runbook.md) — CAPTCHA pauses, form errors, parked postings, `run --resume`, and safe read-only DB inspection.
  3. [docs/workflow.md](docs/workflow.md) — terminal commands, compiled LangGraph `run_graph` transitions, and matching/tailoring rules.
  4. [docs/known-issues.md](docs/known-issues.md) — master defect backlog (`F*`, `R2-*`, `CR1-*`, `R3-*`).

- **Reviewer / Security & Quality Audit:**
  1. [docs/security.md](docs/security.md) — hard-PII exclusion, `SubmissionGate`, opaque `SecretVault` Keychain/MCP boundaries, 3-level field matrix.
  2. [docs/testing-benchmarks.md](docs/testing-benchmarks.md) — TDD discipline, G1–G5 gates, and benchmark metrics.
  3. [docs/development-process.md](docs/development-process.md) — ticket → research → design → plan → TDD → review → docs-sync flow.

### Complete Document Index (`docs/`)

#### Overview & Current State
| File | What it covers | Audience |
|---|---|---|
| [docs/project-status.md](docs/project-status.md) | **Single-stop current status**: verified vs. broken matrix, Mermaid failure & JD cascade diagrams, impact matrix, 5 solutions per Run-3 finding, Run-4 exit criteria | Everyone |
| [docs/product.md](docs/product.md) | Normative capabilities, active state vs. approved target, candidate lifecycle (`RI-D01`–`RI-D15`), Responsible AI frame | Everyone |
| [docs/architecture.md](docs/architecture.md) | Bounded contexts, C4 container diagram, package layout, JD chunking context shaping, hexagonal rules | Developers, Reviewers |
| [docs/workflow.md](docs/workflow.md) | Interactive terminal app, CLI flags, compiled `run_graph` + Auth/Form diagrams, matching & tailoring policy | Developers, Operators |

#### Operation, Testing & Prompts
| File | What it covers | Audience |
|---|---|---|
| [docs/runbook.md](docs/runbook.md) | Operator checks status, CAPTCHA pause, parked jobs, `run --resume`, safe read-only SQLite dump | Operators |
| [docs/demo-command-map.md](docs/demo-command-map.md) | Exact G1–G3 offline commands, `pytest exit 5` rule, and CLI help surfaces | Everyone |
| [docs/testing-benchmarks.md](docs/testing-benchmarks.md) | G1–G5 quality gates, strict TDD rules, prompt/suite table, and benchmark thresholds | Developers, Reviewers |
| [docs/prompts.md](docs/prompts.md) | Registry of all `*_VERSION` prompt constants (AST-checked by `test_prompt_registry.py`) | Developers |

#### Contracts, Security & Data
| File | What it covers | Audience |
|---|---|---|
| [docs/decisions.md](docs/decisions.md) | **Active decisions summary (§0)** + full decision register (`A01`–`A25`, §6–§17) | Everyone |
| [docs/security.md](docs/security.md) | Policy matrix, hard-PII & `SubmissionGate` invariants, Keychain/MCP opaque handles, 3-level field matrix | Security, Developers |
| [docs/persistence.md](docs/persistence.md) | Storage tiers (`application.db`, `run-state.db`, private files, macOS Keychain), CAS, migrations `0001`–`0006` | Developers |
| [docs/acceptance-matrix.md](docs/acceptance-matrix.md) | Normative verification obligations (`AC01`–`AC49`) mapping decisions to test expectations | Reviewers |
| [docs/api-events.md](docs/api-events.md) | Status of optional REST/SSE API and desktop shell (not planned; terminal app only) | Developers |

#### Backlog & History
| File | What it covers | Audience |
|---|---|---|
| [docs/known-issues.md](docs/known-issues.md) | Master defect table (`F1`–`F48`, `R2-F1`–`R2-F18`, `CR1-1`–`CR1-12`, `R3-F1`–`R3-F23`) and deferred `BlockerPolicy` | Everyone |
| [docs/history.md](docs/history.md) | Summary of Stages 01–36 and Run 1–3 audits | Developers |
| [docs/development-process.md](docs/development-process.md) | Owner / Author / Reviewer roles and step-by-step delivery workflow | Contributors |
| [docs/source-notes.md](docs/source-notes.md) | Verification boundaries and offline vs. live evidence limits | Reviewers |

---

## Verification

All checks run strictly offline with zero network or Ollama requirements:

```bash
.venv/bin/ruff check src tests
.venv/bin/mypy --config-file pyproject.toml --no-incremental src tests
.venv/bin/pytest -q
.venv/bin/python -m job_automation bench all --update-docs
```

## License

MIT License. See [LICENSE](LICENSE).
