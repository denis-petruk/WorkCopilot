# WorkCopilot (`job_automation`)

Local-first job application pipeline built as a hexagonal modular monolith in Python. Given a résumé and a target role, WorkCopilot extracts structured candidate facts, searches job boards, scores eligibility deterministically, tailors a 1-page PDF résumé and cover letter, and optionally fills Greenhouse forms in Chrome while stopping before final submission.

### Supported LLM Providers

All LLM roles (`MODEL_EXTRACT`, `MODEL_WRITER`, `MODEL_FORM`) run behind unified `LLMPort` / `LLMToolPort` interfaces with provider-scoped job-model caches:

| Provider | Transport | Default Model | Configuration |
| --- | --- | --- | --- |
| **Ollama** *(default)* | Local (`http://127.0.0.1:11434`) | `qwen3.5:9b` | Local Ollama running; `--provider ollama` |
| **NVIDIA Build** | HTTPS chat-completions (`httpx`) | `nvidia/nemotron-3.5-lightning-30b-a3b` | `NVIDIA_API_KEY`, optional `NVIDIA_MODEL`; `--provider nvidia` |
| **Groq** | HTTPS chat-completions (`httpx`) | `llama-3.3-70b-versatile` | `GROQ_API_KEY`, optional `GROQ_MODEL`; `--provider groq` |

### Architecture at a Glance

```mermaid
flowchart LR
    PDF["Résumé PDF/DOCX"] --> INTAKE["Intake & PII Scrubbing<br/>(SQLite WAL)"]
    INTAKE --> SEARCH["Job Search<br/>(Greenhouse API / JobSpy)"]
    SEARCH --> EXTRACT["JD Chunker & Extraction<br/>(Ollama | NVIDIA | Groq)"]
    EXTRACT --> MATCH["Deterministic Eligibility<br/>& W3 Ranking"]
    MATCH --> TAILOR["Fact-Grounded Tailoring<br/>& 1-Page ReportLab PDF"]
    TAILOR --> FORM["Chrome Form Fill via Patchright<br/>(Manual Submit Gate)"]
```

## Engineering Highlights

- **Strict Hexagonal Boundaries:** Domain packages (`candidate`, `skills`, `jobs`, `tailoring`, `forms`, `resolve`) are pure Python + Pydantic with zero database, HTTP, LangGraph, or browser imports — enforced by `tests/architecture/test_import_boundaries.py`.
- **3-Provider LLM Layer Without Heavy SDKs:** Local `ChatOllama` plus a lean `httpx` chat-completions adapter (`http_chat.py`) for NVIDIA Build and Groq with strict `json_schema` output, automatic `json_object` fallback, tool calling, token/cache telemetry, and secret-redacted errors.
- **Deterministic Eligibility & Grounding:** Hard checks (work authorization, visa sponsorship, clearance, experience years, `any_of` skill groups via a cycle-free skill DAG) run in pure Python. Tailored bullets are fact-cited against confirmed profile entries and checked by a deterministic Document Gate before rendering 1-page PDFs.
- **Human-in-the-Loop & Durable Recovery:** LangGraph `SqliteSaver` checkpoints enable `run --resume` across interruptions; an idempotent `submit_attempts` ledger prevents duplicate clicks; browser automation uses opaque `SecretVault` Keychain handles and never exposes a submit tool to any model.
- **Offline Verification:** Strict `mypy` across all source and test files, `ruff`, and 500+ offline contract tests run in seconds without a live model or browser.

## Quick Start

Requires **Python 3.11+** (tested on **3.13**) and [uv](https://docs.astral.sh/uv/). Google Chrome is only needed for browser form filling.

```bash
uv sync --extra test
cp .env.example .env
```

Configure at least one provider in `.env`:
- **Ollama (default):** local Ollama at `http://127.0.0.1:11434` with `MODEL_EXTRACT=qwen3.5:9b` (plus `MODEL_WRITER` and `MODEL_FORM` for `run`).
- **NVIDIA Build:** set `NVIDIA_API_KEY=...` (override model with `NVIDIA_MODEL`).
- **Groq:** set `GROQ_API_KEY=...` (override model with `GROQ_MODEL`).

### Process a Résumé

```bash
# 1. Local Ollama (default)
.venv/bin/python -m job_automation load /path/to/resume.pdf

# 2. NVIDIA Build
.venv/bin/python -m job_automation load /path/to/resume.pdf --provider nvidia

# 3. Groq
.venv/bin/python -m job_automation load /path/to/resume.pdf --provider groq
```

Set `LLM_PROVIDER=ollama|nvidia|groq` in `.env` to make any provider the default across `app`, `load`, `start`, and `run`.

### One-Command Application (`start`) or Document-Only Run (`run`)

```bash
# Interactive terminal menu (supports drag-and-drop PDF)
.venv/bin/python -m job_automation

# Load a PDF, search public Greenhouse boards, and prepare one application (stops before Submit)
.venv/bin/python -m job_automation start /path/to/resume.pdf --provider groq

# Tailored PDFs only (no browser form)
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --no-form --provider nvidia

# Fill the forms of up to 3 postings from one board and stop each before Submit
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --form-site greenhouse --no-submit --max-postings 3 --provider nvidia
```

Use `--no-form` to stop after PDF generation. When browser filling is enabled, the run stops before final submission so you review the filled form in Chrome and submit manually. `--max-postings` runs keep no application history and need a confirmed profile; see the [runbook](docs/runbook.md#form-check-stop-before-submission). On `load`, the résumé address's home country is recorded as authorized to work without sponsorship; check and correct it in `profile`.

## Offline Verification

```bash
.venv/bin/ruff check src tests
.venv/bin/python -m mypy --config-file pyproject.toml src tests
.venv/bin/python -m pytest -q --tb=short
```

## Project Layout

```text
job_automation/
├── README.md                    # Overview, quick start, and verification
├── CHANGELOG.md                 # Release notes
├── docs/                        # Focused engineering documentation (4 guides)
├── src/job_automation/
│   ├── __main__.py              # `python -m job_automation` entry shim
│   ├── entrypoints/             # CLI, interactive terminal app, bootstrap.py, AppSettings
│   ├── candidate/               # Candidate aggregate, PII scrubbing, merge, v1->v3 migration
│   ├── skills/                  # Skill catalog DAG & pure experience resolver
│   ├── jobs/                    # Deduplication, ATS classifier, matching & ranking
│   ├── tailoring/               # Evidence selection, fact-grounded writer brief, document gate
│   ├── forms/                   # 3-level field policy, SecretVault, SubmissionGate, FormService
│   ├── resolve/                 # Parked-posting resolution & skill gap recommendations
│   ├── orchestration/           # LangGraph run graph & bounded form tool loop
│   ├── infrastructure/          # Ollama / NVIDIA / Groq adapters, SQLite WAL, ReportLab, Patchright, JobSpy, Keychain, traces
│   └── shared/                  # Typed errors, IDs, LLM ports, trace schema
└── tests/                       # Offline contract, architecture, and unit tests
```

## Documentation (`docs/`)

| Document | Contents |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Hexagonal layers, package map, JD context shaping (`chunk_jd`), and coding rules |
| [docs/runbook.md](docs/runbook.md) | Provider setup, CLI commands, CAPTCHA pauses, `run --resume`, reading the run diary, and read-only DB inspection |
| [docs/security.md](docs/security.md) | Hard-PII scrubbing, cloud/local boundaries, 3-level field policy, Keychain, `SubmissionGate`, and what the run diary may contain |
| [docs/decisions.md](docs/decisions.md) | Key architectural decisions and trade-offs |
| [docs/known-issues.md](docs/known-issues.md) | Open defects with did / expected / actual and a fix column |
| [docs/run-diary/](docs/run-diary/) | Anonymized per-run entries (did / expected / actual, one issue per failure) written by every `load` and `run` |

## License

MIT License. See [LICENSE](LICENSE).
