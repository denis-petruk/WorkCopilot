# WorkCopilot (`job_automation`)

Local-first job application automation built with a **hexagonal, domain-first modular monolith**, structured local LLM inference via Ollama, deterministic matching and 1-page PDF rendering, human-gated Patchright form filling (driving the installed Google Chrome), owner-only JSONL LLM tracing, and per-stage offline/live benchmarks with `pandas`-generated charts.

> **740 offline tests passing · 7/7 benchmark stages PASS · Python 3.13 · Strict `mypy` & `ruff` clean · Zero cloud data leaks**

Everything runs locally on your machine: résumé files, SQLite database, tailored PDFs, browser profile, and LLM traces stay inside your private data directory (`0o700` / `0o600`).

---

## Benchmark Snapshot (Generated via `pandas`)

Every pipeline stage is evaluated on separate **tuning** and **held-out** splits. Running `python -m job_automation.bench all --update-docs` aggregates metrics in a `pandas.DataFrame`, exports [`benchmarks/metrics_latest.csv`](benchmarks/metrics_latest.csv), and refreshes both charts and [`benchmarks/README.md`](benchmarks/README.md):

![Benchmark Accuracy and Deterministic Share](benchmarks/charts/benchmark_accuracy_and_determinism.svg)

![LLM Calls and Latency by Stage](benchmarks/charts/llm_calls_and_latency.svg)

---

## Quick Start

Requires Python 3.11+ (tested on 3.13) and [uv](https://docs.astral.sh/uv/) (or a standard `.venv`).

```bash
uv sync --locked --extra test --extra browser
cp .env.example .env
```

### Interactive Terminal App (Recommended)

Launch the single-file terminal app with no arguments:

```bash
.venv/bin/python -m job_automation
```

From one screen you can:
1. **Load / replace résumé** (PDF, DOCX, TXT, MD — drag-and-drop paths supported; immediately ready to run).
2. **View / quick-edit profile** (human-readable summary, contact details, and country work authorizations).
3. **Run job search & tailoring** (remembers your last title and location; stop after PDF generation or continue into the browser form stage).
4. **Run benchmarks** (all stages or one stage, offline or `--live` with Ollama; updates [`benchmarks/README.md`](benchmarks/README.md), CSV metrics, and SVG charts).
5. **Inspect LLM traces** (recent calls, models, prompt versions, token counts, latency, and errors).
6. **Settings & DB reset** (toggle document review / final submission review, or archive `application.db` for a clean start).

### Direct One-Step CLI

```bash
# Load a résumé (immediately ready for search & tailoring)
.venv/bin/python -m job_automation load /path/to/resume.pdf

# Run bounded pipeline (JobSpy -> JD extraction -> matching -> 1-page PDF résumé & cover letter)
.venv/bin/python -m job_automation run --title "Junior AI Developer" --location CA --no-form

# Inspect the last 25 LLM trace events
.venv/bin/python -m job_automation traces 25

# Run all 7 benchmark stages and update docs + pandas charts + CSV
.venv/bin/python -m job_automation bench all --update-docs

# Archive application.db and start fresh
.venv/bin/python -m job_automation reset --yes
```

---

## Architecture & Project Layout

Domain packages (`candidate`, `skills`, `jobs`, `tailoring`, `forms`, `resolve`) are pure Python + Pydantic with **zero** database, HTTP, Patchright, JobSpy, or Ollama imports. All I/O lives in `infrastructure/` and is wired in `bootstrap.py`. Import direction is enforced in CI by [`tests/test_import_boundaries.py`](tests/test_import_boundaries.py).

```text
job_automation/
├── CHANGELOG.md                 # Chronological "what & why" engineering change log
├── src/job_automation/
│   ├── __main__.py              # Unified entry point (terminal app or CLI)
│   ├── app.py                   # Single-file interactive terminal app & CLI dispatcher
│   ├── config.py                # Validated AppSettings (.env + JOB_AGENT_* overrides)
│   ├── bootstrap.py             # Composition root (DI, locks, tracing)
│   ├── bench.py                 # Benchmark CLI runner & doc/chart generator
│   ├── intake_cli.py            # Low-level intake & skill-catalog CLI
│   ├── job_search_cli.py        # Low-level search, tailoring & form-stage CLI
│   ├── candidate/               # Candidate aggregate (v1->v2->v3), PII scrubbing, extraction rules
│   ├── skills/                  # Skill catalog, cycle-free relation graph, deterministic resolver
│   ├── jobs/                    # JobPreferences, OD-25 deduplication, policies, bounded pipeline
│   ├── tailoring/               # Grounded evidence selection, deterministic checks, review flow
│   ├── forms/                   # ATS form filling, account flow, fail-closed submission gate
│   ├── resolve/                 # Parked-posting resolution & gap-ranked recommendations
│   ├── shared/                  # Errors, typed IDs, LLMPort contract, TraceEvent schema
│   ├── benchmarks/              # Typed benchmark suites + pandas SVG chart & CSV reporter
│   └── infrastructure/
│       ├── llm/                 # Single Ollama adapter + prompt modules (resume, jobs, tailor, forms)
│       ├── storage/             # SQLite WAL + forward migrations (0001..0004), atomic file repos
│       ├── documents/           # PDF/DOCX/TXT/MD decoder & deterministic 1-page Times PDF writer
│       ├── browser/             # Patchright JD reader (installed Chrome, persistent profile) & windowed ATS form controller
│       ├── trace_sink.py        # Owner-only JSONL trace sink & TracingLLMPort
│       ├── jobspy_adapter.py    # Process-isolated JobSpy lookup with coverage & PII guard
│       ├── credentials.py       # OS Keychain secret storage
│       └── mail.py              # IMAP verification code reader
├── benchmarks/
│   ├── README.md                # Auto-updated metrics snapshot, charts & prompt revision history
│   ├── metrics_latest.csv       # Pandas-exported latest benchmark metrics
│   ├── charts/                  # Pandas-generated vector SVG charts
│   ├── 02-match/ .. 16-extraction/  # Tuning & held-out benchmark datasets
└── tests/                       # 740 offline tests (unit, workflow, storage, boundaries, PDF, CLI, charts)
```

---

## Development Stages & Engineering Highlights

| Stage | Capability | Verification |
|---|---|---|
| **Stage 1 — Résumé Intake** | Privacy-first local PII scrubbing before LLM calls, single-call structured extraction (`resume-extraction-v11`), deterministic validation & `v1→v2→v3` migration, SQLite WAL + CAS storage | [`test_intake_workflow.py`](tests/test_intake_workflow.py), [`test_intake_storage.py`](tests/test_intake_storage.py) |
| **Stage 2 — Skill Graph & Resolver** | Industry-neutral skill catalog with aliases and cycle-free directed relations (`equivalent_to`, `implies`, `related_to`); pure interval-union experience calculator | [`test_skill_catalog_and_resolver.py`](tests/test_skill_catalog_and_resolver.py) |
| **Stage 3 — Job Search & Requirements** | Process-isolated JobSpy discovery, `OD-25` deduplication, pre-LLM filtering, heading-based JD chunking, verbatim-evidence requirement extraction (`job-model-extract-v5`) | [`test_job_search_workflow.py`](tests/test_job_search_workflow.py), `bench 02-match`, `bench 16-extraction` |
| **Stage 4 — Grounded Tailoring & PDFs** | Confirmed-evidence selection, 1 writer call for résumé + cover letter, Python-rendered headers/dates/employers, deterministic 1-page Times PDF output (`reportlab`) | [`test_tailoring.py`](tests/test_tailoring.py), [`test_pdf_writer.py`](tests/test_pdf_writer.py), `bench 03-tailor` |
| **Stage 5 — Forms & Human-Gated Submit** | Windowed Patchright ATS filling (Chrome channel, no bundled browser download), Keychain-backed site accounts, IMAP verification codes, CAPTCHA pause, mandatory human final review before submit | [`test_forms.py`](tests/test_forms.py), [`test_run_form_stage.py`](tests/test_run_form_stage.py), `bench 04-forms` |
| **Stage 6 — Parked Resolution** | Re-routing of parked postings after clarifying work authorization or missing fields, plus gap-ranked skill recommendations | [`test_resolve.py`](tests/test_resolve.py), `bench 05-resolve` |
| **Stage 7 — Bounded Pipeline, Tracing & Analytics** | End-to-end bounded `run` pipeline, owner-only JSONL LLM traces (`<app_data_root>/traces/`), single-file terminal app, and `pandas`-generated benchmark charts | [`test_run_pipeline.py`](tests/test_run_pipeline.py), [`test_app_and_tracing.py`](tests/test_app_and_tracing.py), [`test_benchmark_charts.py`](tests/test_benchmark_charts.py) |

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

- **Hardening & edge-case polish (Stage 17)**: fail-loud transient error handling across live runs, sponsorship-check edge cases, and opt-in local developer diagnostics.
- **Live Ollama prompt A/B sweeps**: run `--live` benchmarks across `02-match`, `03-tailor`, `04-forms`, and `16-extraction` to compare candidate prompt revisions on unseen held-out cases and plot multi-revision accuracy/cost trends via `pandas`.
- **Expanded ATS form coverage**: additional deterministic field-mapping fixtures for common multi-step ATS layouts while preserving the fail-closed human submission gate.

---

## Verification

All checks run strictly offline with zero network or Ollama requirements:

```bash
.venv/bin/ruff check src tests
.venv/bin/mypy --config-file pyproject.toml --no-incremental src tests
.venv/bin/pytest -q
.venv/bin/python -m job_automation.bench all --update-docs
```

## License

MIT License. See [LICENSE](LICENSE).
