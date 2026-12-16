# Testing & Benchmarks Guide

One of the best things about working in `job_automation` is that you never need Ollama, Chrome, a live job board, or real personal data to run the full test suite or benchmarks. Every check runs **100% offline** in seconds using synthetic fixtures and typed fake ports.

This guide explains how our tests and benchmark suites are structured so you know where to add tests and how to measure prompt or pipeline changes.

---

## How the Test Suite Is Organized

`tests/` mirrors the package structure of `src/job_automation/`:

| Folder | What It Tests | Why It Matters |
| --- | --- | --- |
| `tests/unit/<context>/` | Pure domain rules (PII scrubbing, skill DAG & experience intervals, matching/ranking, tailoring grounding, form field rules, `run_edges` routing) | Fast, zero-I/O verification of core business logic |
| `tests/infrastructure/<tech>/` | Concrete adapters (SQLite migrations & CAS, ReportLab PDF writer, Patchright DOM fixtures, MCP/IMAP mail, JSONL traces, LLM prompt/budget adapters) | Verifies adapter contracts against local temp databases and synthetic HTML |
| `tests/entrypoints/` | CLI parsing, interactive menu flows, preflight checks, `run --resume`, and trace display | Catches user-facing CLI regressions without touching real sites |
| `tests/integration/` | Multi-context workflows wired end to end with fake ports (intake, full `run` graph interrupts, restart/resume pairs, form filling) | Proves layers work together across boundaries |
| `tests/architecture/` | Static AST checks enforcing hexagonal boundaries and docs sync | Prevents accidental architectural drift |
| `tests/benchmarks/` | Verifies benchmark runners, scorers, CSV/chart export, and resume accounting | Keeps benchmark measurements honest and reproducible |
| `tests/support/` | Shared synthetic builders and typed fake ports (`LLMPort`, `PagePort`, `MailPort`, `JobSearchPort`, `CredentialStore`) | Keeps tests DRY and deterministic |

For checks using the same forms split and inputs, reuse one offline benchmark result for the case-level and summary assertions. Keep each assertion explicit so a failure still identifies the behavior that changed.

Recorded extraction replay checks behavior against captured responses; it does not establish live model accuracy or latency. Measure those separately with a live comparison.

### Architecture Guardrails Worth Knowing Up Front

Three automated tests will catch you early if you break a structural invariant:

- **`tests/architecture/test_import_boundaries.py`** — fails if any `domain/` module imports SQLite, HTTP, Ollama, LangChain, Patchright, or `infrastructure/`.
- **`tests/architecture/test_langgraph_boundary.py`** — ensures `langgraph` is imported *only* by `orchestration/run_graph.py`, `orchestration/form_graph.py`, and `entrypoints/bootstrap.py`.
- **`tests/infrastructure/llm/test_prompt_registry.py`** — inspects every `*_VERSION` constant under `infrastructure/llm/` (plus `SCORER_VERSION` and `TAILORING_VERSION`) by AST and fails if `docs/prompts.md` is out of sync.
- **`tests/unit/orchestration/test_run_graph_topology.py`** — confirms the compiled LangGraph diagram in `docs/workflow.md` matches `build_run_graph().get_graph().draw_mermaid()`.

---

## How the 7 Benchmark Suites Work

Unit tests verify individual functions; **benchmarks measure end-to-end quality, accuracy, safety, and LLM call budgets** across realistic synthetic cases. Running `bench all --update-docs` refreshes `benchmarks/README.md`, `benchmarks/metrics_latest.csv`, `benchmarks/charts/*.svg`, and `benchmarks/charts/trends.svg` (last 30 revisions from `history.csv`). For local model comparisons outside CI, `bench all --live --save-dir DIR` runs the four live suites in order and writes `live-sweep.md` plus per-suite JSON outside Git (`--update-docs` and in-git paths exit with status 2).

Every benchmark suite lives as code in `src/job_automation/benchmarks/` and data in `benchmarks/<suite>/` with two strictly separated splits:

- **`tuning/`** — cases you may inspect and iterate against while refining rules or prompts.
- **`held-out/`** — evaluation cases kept separate from tuning to catch overfitting. Reference answers never reach any model or repair prompt.

| Suite | What It Measures | Key Prompt / Scorer |
| --- | --- | --- |
| `02-match` | JD requirement extraction accuracy, skill matching, ATS site classification, year-only midpoint eligibility, and skip/proceed routing | `job-model-extract-v8`, `factual-scorer-v1` |
| `03-tailor` | Brief recall, grounded bullet retention, zero unsupported claims, document gate hard-flag recall, and PDF/text render structure | `tailoring-draft-v4` |
| `04-forms` | Whole-page form answers, custom dropdown selection, multi-step login & registration, MCP/IMAP email codes, legal/hard-PII protection (`0` leaks, `0.0` legal overrides), and CAPTCHA pause/resume | `form-answers-v3`, `form-tool-v1`, `form-open-writer-v1` |
| `05-resolve` | Parked-posting re-routing, employer/country answer scope isolation, and gap-ranked recommendations | `recommend-v1` |
| `07-run` | Full end-to-end `run` graph with document gate, human interrupts, login/registration, and `--no-submit` | `form-answers-v3`, `form-tool-v1`, `form-open-writer-v1` |
| `11-pipeline` | Multi-posting batch ranking (`W3`), hard-years & degree evaluation, document-gate parking, and crash/restart `run --resume` with zero repeated LLM calls | `job-model-extract-v8` |
| `16-extraction` | Structured `any_of` requirement groups, metadata-footer exclusion, verbatim skill recall, country fallback, sponsorship denial verification, and résumé skill recall | `job-model-extract-v8` |

### Understanding Benchmark Artifacts

Running `bench all --update-docs` executes all 7 suites offline and automatically refreshes:
- `benchmarks/<suite>/results.json` — per-case pass/fail, scores, call counts, and latencies.
- `benchmarks/metrics_latest.csv` — latest summary table exported via `pandas`.
- `benchmarks/history.csv` — append-only log tracking metrics across branches/commits so regressions are easy to spot.
- `benchmarks/charts/overview.svg` and `benchmarks/charts/<suite>.svg` — deterministic SVG charts drawn by `src/job_automation/benchmarks/charts.py`.
- `benchmarks/README.md` — human-readable snapshot table and chart gallery.

---

## Everyday Commands for Contributors

Run these from the repository root using the project `.venv`:

```bash
# 1. Syntax compile check
.venv/bin/python -m compileall -q src tests

# 2. Full offline test suite (1,590+ tests; zero network or Ollama required)
.venv/bin/python -m pytest -q --tb=short -p no:cacheprovider

# 3. Lint and strict static type checking
.venv/bin/ruff check src tests
.venv/bin/python -m mypy --config-file pyproject.toml --no-incremental src tests

# 4. Run all 7 offline benchmark suites and refresh charts + docs
.venv/bin/python -m job_automation bench all --update-docs

# 5. Re-draw charts from existing results.json without re-running suites
.venv/bin/python -m job_automation bench charts
```

### Testing a Prompt Change Against Live Ollama

Offline benchmarks use recorded model outputs for fast CI. When you modify a prompt or test a different local model, run live comparisons on `02-match`, `03-tailor`, `04-forms`, or `16-extraction` and compare the saved outputs side by side:

```bash
# Save baseline run and candidate run outside Git
.venv/bin/python -m job_automation bench 02-match --live --save-dir /tmp/bench-baseline
.venv/bin/python -m job_automation bench 02-match --live --save-dir /tmp/bench-candidate

# Compare accuracy, calls/item, and latency
.venv/bin/python -m job_automation bench --compare /tmp/bench-baseline/02-match.json /tmp/bench-candidate/02-match.json
```

A prompt change is worth keeping only when held-out accuracy improves (or holds steady) without blowing past call or latency budgets.
