# WorkCopilot (`job_automation`)

Local-first job application automation built with a **hexagonal, domain-first modular monolith**, structured local LLM inference via Ollama, deterministic matching and 1-page PDF rendering, human-gated Patchright form filling (driving the installed Google Chrome), owner-only JSONL LLM tracing, and per-stage offline/live benchmarks with `pandas`-generated charts.

> **740 offline tests passing · 7/7 benchmark stages PASS · Python 3.13 · Strict `mypy` & `ruff` clean · Zero cloud data leaks**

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
│   └── infrastructure/
│       ├── llm/                 # Single Ollama adapter + prompt modules (resume, jobs, tailor, forms)
│       ├── storage/             # SQLite WAL + forward migrations (0001..0004), atomic file repos
│       ├── documents/           # PDF/DOCX/TXT/MD decoder & deterministic 1-page Times PDF writer
│       ├── browser/             # Patchright JD reader (installed Chrome, persistent profile) & windowed ATS form controller
│       ├── search/              # Process-isolated JobSpy lookup with coverage & PII guard; employer text fetch
│       ├── mail/                # IMAP verification code reader
│       ├── secrets/             # OS Keychain secret storage
│       ├── locking/             # Native advisory locks shared by every process using one app-data root
│       ├── plain_text.py        # Plain text from untrusted HTML/markup (hidden blocks, tags, control chars dropped)
│       ├── tracing/             # Owner-only JSONL trace sink & TracingLLMPort
│       └── locking/             # Local single-run lock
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
| **Stage 3 — Job Search & Requirements** | Process-isolated JobSpy discovery, `OD-25` deduplication, pre-LLM filtering, heading-based JD chunking, verbatim-evidence requirement extraction (`job-model-extract-v5`) | [`test_job_search_workflow.py`](tests/unit/jobs/test_job_search_workflow.py), `bench 02-match`, `bench 16-extraction` |
| **Stage 4 — Grounded Tailoring & PDFs** | Confirmed-evidence selection, 1 writer call for résumé + cover letter, Python-rendered headers/dates/employers, deterministic 1-page Times PDF output (`reportlab`) | [`test_tailoring_service_draft_review_and_handoff.py`](tests/unit/tailoring/test_tailoring_service_draft_review_and_handoff.py), [`test_pdf_writer.py`](tests/infrastructure/documents/test_pdf_writer.py), `bench 03-tailor` |
| **Stage 5 — Forms & Human-Gated Submit** | Windowed Patchright ATS filling (Chrome channel, no bundled browser download), Keychain-backed site accounts, IMAP verification codes, CAPTCHA pause, mandatory human final review before submit | [`test_form_service_fill_pause_and_gate.py`](tests/unit/forms/test_form_service_fill_pause_and_gate.py), [`test_run_with_forms.py`](tests/integration/test_run_with_forms.py), `bench 04-forms` |
| **Stage 6 — Parked Resolution** (wired into `run` through the run graph's resolve step, stage 31) | Re-routing of parked postings after clarifying work authorization or missing fields, plus gap-ranked skill recommendations | [`test_parked_posting_resolution.py`](tests/unit/resolve/test_parked_posting_resolution.py), `bench 05-resolve` |
| **Stage 7 — Bounded Pipeline, Tracing & Analytics** | End-to-end bounded `run` pipeline, owner-only JSONL LLM traces (`<app_data_root>/traces/`), single-file terminal app, and `pandas`-generated benchmark charts | [`test_run_pipeline.py`](tests/integration/test_run_pipeline.py), [`test_terminal_app.py`](tests/entrypoints/test_terminal_app.py), [`test_benchmark_charts.py`](tests/benchmarks/test_benchmark_charts.py) |
| **Stage 31 — Run Graph** | The whole `run` is one LangGraph graph with interrupts (CAPTCHA, document review, final review, resolve), `SqliteSaver` resume (`run --resume`), outcomes `applied`/`parked`/`failed` (migration `0006`), a submit ledger, sha256 document checks, and up to `RUN_MAX_POSTINGS` ranked postings per run (default 3, capped at 5) | [`test_run_resume_command.py`](tests/entrypoints/test_run_resume_command.py), `bench 11-pipeline`, `bench 07-run` |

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
- **Stage 23 sweep (re-planned after the audit fixes): live Ollama prompt A/B sweeps**: run `--live` benchmarks across `02-match`, `03-tailor`, `04-forms`, and `16-extraction` to compare candidate prompt revisions on unseen held-out cases and plot multi-revision accuracy/cost trends via `pandas`.
- **Owner operator checks**: the no-form run is done; the form-on run and the Greenhouse form check hit form errors (open, see [`docs/known-issues.md`](docs/known-issues.md)). Still pending: a form-on run that succeeds, and automatic site login. `MODEL_FORM` must be configured before a form-on run.
- **Expanded ATS form coverage**: additional deterministic field-mapping fixtures for common multi-step ATS layouts while preserving the fail-closed human submission gate.

Product documentation (architecture, testing and benchmarks, security, decisions, known issues, runbook, prompts) lives in [`docs/`](docs/).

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
