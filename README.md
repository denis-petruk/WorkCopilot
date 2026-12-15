# WorkCopilot (`job_automation`)

**A local-first, privacy-preserving job application assistant built in Python 3.13.**

WorkCopilot automates the tedious parts of applying for jobs—parsing a master résumé, searching and deduplicating postings, scoring skill-group compatibility, tailoring truthful 1-page PDFs, and filling ATS web forms—while keeping **100% of candidate data and LLM inference on your own machine** and putting deterministic Python and human review gates in front of every high-stakes action.

> **`1,590` offline tests passing · `7/7` benchmark suites PASS · Python 3.13 · Strict `mypy` & `ruff` clean · Zero cloud LLM calls**

---

## Why This Project Exists

Most AI job-application tools send personal data to cloud APIs, stuff unverified keywords onto résumés, or hand uncontrolled browser actions to an LLM. WorkCopilot takes the opposite engineering approach:

- **Privacy by architecture:** Every model call runs against a local Ollama server (`SerializedLLMPort`). Contact details and hard PII (SSN/SIN, date of birth, government IDs, clearances) are scrubbed deterministically before any prompt is built, passwords stay strictly in the OS Keychain, and JSONL traces record metadata only (`0600`).
- **Deterministic Python owns the decisions:** Eligibility checks, alias-aware skill matching, batch ranking, fact-cited résumé grounding, PDF layout, hard-PII blocking, CAPTCHA pauses, and final submission gates are pure Python covered by unit and benchmark tests. Local models read text, draft prose, and handle multi-step auth/form pages only inside strict tool and call caps.
- **Durable human-in-the-loop orchestration:** The end-to-end `run` pipeline is a compiled **LangGraph state graph** backed by SQLite checkpoints (`run-state.db`), so you can pause at a CAPTCHA, review tailored PDFs, inspect a filled form, or hit `Ctrl-C` and resume later with zero repeated search or LLM calls.
- **Measurable engineering rigor:** Every pipeline stage has dedicated offline tuning and held-out benchmark suites with automated `pandas` SVG charts and CSV tracking—so prompt or rule changes are evaluated with numbers rather than guesswork.

---

## Benchmark Snapshot

Every pipeline stage is evaluated offline on separated **tuning** and **held-out** datasets (`--live` swaps in local Ollama when comparing real models). Running `bench all --update-docs` refreshes [`benchmarks/metrics_latest.csv`](benchmarks/metrics_latest.csv), appends to [`benchmarks/history.csv`](benchmarks/history.csv), updates [`benchmarks/README.md`](benchmarks/README.md), and redraws deterministic SVG charts:

![All benchmark suites at a glance](benchmarks/charts/overview.svg)

Per-suite breakdowns (accuracy vs. pass floor, zero-call deterministic share, calls/item, p50 latency, and case-by-case pass/fail bars) live under `benchmarks/charts/<suite>.svg`, drawn by `src/job_automation/benchmarks/charts.py`.

---

## Key Capabilities & Engineering Highlights

| Capability | How It Works |
| --- | --- |
| **Privacy-First Résumé Intake** | Parses PDF, DOCX, TXT, or Markdown; scrubs contacts & hard PII locally before single-call structured extraction (`resume-extraction-v11`); merges re-imports safely with optimistic locking (`revision`) and `v1 → v2 → v3` upgrades in SQLite WAL. |
| **Skill Catalog & Pure Resolver** | Industry-neutral skill DAG (`equivalent_to`, `implies`, `related_to`, cycle-validated) with a pure, zero-I/O experience interval resolver. |
| **Context-Engineered Job Extraction** | Process-isolated JobSpy search, `OD-25` deduplication, deterministic section chunker (`chunk_jd` with metadata-footer stripping), zero-token prescreen, JD-hash caching, and single-call verbatim-grounded extraction (`job-model-extract-v8`) with deterministic sponsorship verification, verbatim skill recall, and posting-country fallback. |
| **Group Matching & W3 Ranking** | Evaluates hard eligibility (country authorization, visa sponsorship, clearance, strict years with degree alternatives) and `any_of` required skill groups; ranks passing jobs by required coverage → preferred coverage → met groups → batch order. |
| **Truthful 1-Page PDF Tailoring** | One combined writer call (`tailoring-draft-v4`) writes fact-cited bullets and a cover letter while Python renders employers, titles, dates, education, and contacts, enforces a deterministic Document Gate, and auto-fits 1-page Letter PDFs via ReportLab. |
| **Hybrid Auth & Form Filling** | Windowed Patchright driving installed Google Chrome; deterministic prefill + 3-level field policy (legal/PII Python-only, open writing via `FormOpenWriter`, screening options validated against live DOM); bounded 11-tool LangGraph loop (`form-tool-v1`, zero submit tools) backed by opaque `SecretVault` Keychain handles and MCP/IMAP email code retrieval; CAPTCHA pause and fail-closed `SubmissionGate`. |
| **Durable Resume & Resolution** | LangGraph `SqliteSaver` checkpoints support `run --resume` without redoing completed stages; idempotent `submit_attempts` prevents duplicate clicks; built-in `resolve` finishes parked postings and surfaces gap-ranked project/certification suggestions. |

---

## Quick Start

Requires **Python 3.11+** (tested on **3.13**), [uv](https://docs.astral.sh/uv/), local [Ollama](https://ollama.com/) (for live runs), and Google Chrome (for browser form filling).

```bash
uv sync --locked --extra test --extra browser
cp .env.example .env
```

Configure `MODEL_EXTRACT`, `MODEL_WRITER`, and `MODEL_FORM` in `.env` (`MODEL_FORM` is required for form-enabled runs; `--no-form` does not need it).

### Interactive Terminal App (Recommended)

Launch the unified terminal app with no arguments:

```bash
.venv/bin/python -m job_automation
```

From one screen you can load/replace a résumé, inspect or edit profile details and country work authorizations, launch bounded runs, run offline or live benchmarks, inspect metadata-only LLM traces, toggle review gates, or reset `application.db`.

### Direct One-Step CLI

```bash
# Import a master résumé
.venv/bin/python -m job_automation load /path/to/resume.pdf

# Run search -> extraction -> matching -> 1-page tailored PDFs (stop before browser forms)
.venv/bin/python -m job_automation run --title "Junior AI Developer" --location CA --no-form

# Target one ATS host and dry-run through form filling without submitting
.venv/bin/python -m job_automation run \
  --title "FullStack Developer" \
  --location "Toronto, ON, CA" \
  --form-site greenhouse \
  --no-submit

# Pause at any prompt with Ctrl-C, then continue later without repeating search or LLM calls
.venv/bin/python -m job_automation run --resume
.venv/bin/python -m job_automation run --resume <RUN_ID>

# Inspect the last 25 metadata-only LLM trace events
.venv/bin/python -m job_automation traces 25

# Run all 7 offline benchmark suites and refresh docs, CSVs, and SVG charts
.venv/bin/python -m job_automation bench all --update-docs

# Archive application.db and start fresh
.venv/bin/python -m job_automation reset --yes
```

---

## Offline Verification & Demo Commands

You can verify the entire codebase **strictly offline**—zero network calls, zero Ollama server, zero Chrome sessions, and zero personal data required:

| Check | Command | What It Verifies |
| --- | --- | --- |
| **Dependency lock** | `uv lock --check` | `pyproject.toml` and `uv.lock` are consistent |
| **Syntax compile** | `.venv/bin/python -m compileall -q src tests` | Clean bytecode compilation across all modules |
| **Offline test suite** | `.venv/bin/python -m pytest -q --tb=short -p no:cacheprovider` | `1,590` unit, adapter, entrypoint, integration, architecture, and benchmark tests (non-empty collection required; exit code `5` means zero tests ran) |
| **Lint** | `.venv/bin/ruff check src tests` | Zero lint issues (`line-length=120`, rules `E/F/I/UP/B`) |
| **Strict typing** | `.venv/bin/python -m mypy --config-file pyproject.toml --no-incremental src tests` | Strict static type checking with the Pydantic plugin |
| **Offline benchmarks** | `.venv/bin/python -m job_automation bench all --update-docs` | All `7/7` benchmark suites PASS + refreshes `benchmarks/README.md`, CSVs, and SVGs |
| **CLI help smoke** | `.venv/bin/python -m job_automation --help` and `... run --help` | Single argparse surface loads cleanly offline |

---

## Architecture & Project Layout

Domain packages (`candidate`, `skills`, `jobs`, `tailoring`, `forms`, `resolve`) are pure Python + Pydantic with **zero** SQLite, HTTP, Ollama, LangGraph, JobSpy, or Patchright imports. All I/O adapters live under `infrastructure/` and are wired in `entrypoints/bootstrap.py`. Import rules are enforced automatically by [`tests/architecture/test_import_boundaries.py`](tests/architecture/test_import_boundaries.py) and [`tests/architecture/test_langgraph_boundary.py`](tests/architecture/test_langgraph_boundary.py).

```text
job_automation/
├── README.md                    # Project overview, proof points, quick start, and verification map
├── CHANGELOG.md                 # Concise chronological release notes (what changed and why)
├── docs/                        # Developer onboarding & user guides (see index below)
├── src/job_automation/
│   ├── __main__.py              # `python -m job_automation` entry shim
│   ├── entrypoints/             # Unified CLI & interactive terminal app, composition root (bootstrap.py), AppSettings
│   ├── candidate/               # Candidate aggregate, local PII scrubbing, merge, v1->v3 migration
│   ├── skills/                  # Canonical skill catalog DAG & pure qualification/experience resolver
│   ├── jobs/                    # JobPreferences, OD-25 dedupe, ATS site classifier, matching & W3 ranking
│   ├── tailoring/               # Evidence ranking, fact-grounded writer brief, document gate, résumé renderer
│   ├── forms/                   # 3-level field policy, SecretVault, FormToolbox, SubmissionGate, FormService
│   ├── resolve/                 # Parked-posting resolution & shared gap recommendations
│   ├── orchestration/           # LangGraph run graph (run_graph.py, run_edges.py) & bounded form loop (form_graph.py)
│   ├── infrastructure/          # ChatOllama + versioned prompts, SQLite WAL (0001–0006), ReportLab PDF, Patchright, JobSpy, MCP/IMAP mail, Keychain, locks, JSONL traces
│   ├── shared/                  # Typed errors, IDs, LLMPort/LLMToolPort contracts, TraceEvent schema
│   └── benchmarks/              # Typed benchmark suites + pandas SVG chart & CSV exporter
├── benchmarks/                  # Tuning/held-out datasets, metrics_latest.csv, history.csv, SVG charts, benchmarks/README.md
└── tests/                       # Offline suite mirroring src: unit/, infrastructure/, entrypoints/, integration/, architecture/, benchmarks/, support/
```

---

## Current Status & Honesty Note

The offline architecture, safety boundaries, and all 7 benchmark suites are **green** (`1,590` tests passing). Recent live end-to-end testing confirmed zero-secret traces, clean preflight checks, and safe form exits while uncovering active real-world parsing, experience-bound, PDF layout, and external-ATS cookie-banner bugs. All open issues and the upstream-to-downstream fix plan are documented transparently in [`docs/project-status.md`](docs/project-status.md) and [`docs/known-issues.md`](docs/known-issues.md).

---

## Documentation Guide (`docs/`)

Every document in `docs/` is written as a practical engineering onboarding guide—explaining *why* things are built this way and *what* each part owns:

### Recommended Reading Paths
- **Evaluating the engineering & architecture:** [docs/product.md](docs/product.md) → [docs/architecture.md](docs/architecture.md) → [docs/decisions.md](docs/decisions.md) → [docs/security.md](docs/security.md)
- **Contributing code or fixing open bugs:** [docs/project-status.md](docs/project-status.md) → [docs/known-issues.md](docs/known-issues.md) → [docs/architecture.md](docs/architecture.md) → [docs/testing-benchmarks.md](docs/testing-benchmarks.md)
- **Running the app locally:** [Quick Start](#quick-start) → [docs/workflow.md](docs/workflow.md) → [docs/runbook.md](docs/runbook.md)

### All Documents

| Document | What It Covers |
| --- | --- |
| [docs/product.md](docs/product.md) | What the app does, Responsible AI controls, candidate lifecycle, and intentional non-goals |
| [docs/architecture.md](docs/architecture.md) | Hexagonal layers, system diagram, package map, JD context shaping (`chunk_jd`), and coding rules |
| [docs/workflow.md](docs/workflow.md) | Interactive menu, CLI flags, compiled LangGraph diagram, Document Gate, Auth/Form loop, and call budgets |
| [docs/decisions.md](docs/decisions.md) | Key architectural and product decisions—what we chose, why, and what we rejected |
| [docs/security.md](docs/security.md) | Hard-PII scrubbing, 3-level field policy, `SubmissionGate`, OS Keychain / `SecretVault`, MCP/IMAP mail safety |
| [docs/persistence.md](docs/persistence.md) | SQLite `application.db` (`0001–0006`), `run-state.db` checkpoints, private files, CAS, and deletion rules |
| [docs/prompts.md](docs/prompts.md) | Versioned LLM prompt catalog with caps and concrete input/output examples (checked by CI) |
| [docs/testing-benchmarks.md](docs/testing-benchmarks.md) | Offline test layout, architecture guardrails, 7 benchmark suites, and live Ollama A/B comparison |
| [docs/runbook.md](docs/runbook.md) | Preflight checklist, CAPTCHA pauses, form errors, parked jobs, `run --resume`, and safe read-only DB inspection |
| [docs/project-status.md](docs/project-status.md) | Crisp summary of verified capabilities, live gaps, and the 5-milestone recovery roadmap |
| [docs/known-issues.md](docs/known-issues.md) | Currently open, unresolved issues grouped by pipeline stage |
| [docs/history.md](docs/history.md) | Concise chronological timeline of major decisions and outcomes |

---

## License

MIT License. See [LICENSE](LICENSE).
