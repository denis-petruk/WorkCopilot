# WorkCopilot (`job_automation`)

WorkCopilot turns a résumé and a job posting into a match assessment, a tailored résumé and a cover letter. The terminal app keeps storage, eligibility, ranking, PDF rendering and form controls local. Live inference is moving to NVIDIA through LangChain's `ChatNVIDIA`.

**Development status:** The [v1.0 target](docs/project-status.md) is one reliable route through Greenhouse, ending before final submission. Offline tests cover specific contracts, not the complete live workflow. A [sanitized NVIDIA trial](docs/history.md#december-16-2026--choosing-nvidia-for-inference) recovered 8 of 9 expected roles. It did not establish production readiness.

**Choose how far to go.** Use `--no-form` to stop after document generation. A form-enabled run stops before final submission by default, but a site may receive uploaded files or save answers earlier. Neither mode disables network access.

## Key Capabilities & Engineering Highlights

| Capability | How It Works |
| --- | --- |
| **Privacy-First Résumé Intake** | Parses PDF, DOCX, TXT, or Markdown; scrubs contacts & hard PII locally before structured extraction; merges re-imports safely with optimistic locking (`revision`) and `v1 → v2 → v3` upgrades in SQLite WAL. |
| **Skill Catalog & Pure Resolver** | Industry-neutral skill DAG (`equivalent_to`, `implies`, `related_to`, cycle-validated) with a pure, zero-I/O experience interval resolver. |
| **Context-Engineered Job Extraction** | Direct Greenhouse board lookup or process-isolated JobSpy search, `OD-25` deduplication, deterministic section chunker (`chunk_jd` with metadata-footer stripping), zero-token prescreen, JD-hash caching, and single-call verbatim-grounded extraction (`job-model-extract-v8`) with deterministic sponsorship verification, verbatim skill recall, and posting-country fallback. |
| **Group Matching & W3 Ranking** | Evaluates hard eligibility (country authorization, visa sponsorship, clearance, strict years with degree alternatives) and `any_of` required skill groups; ranks passing jobs by required coverage → preferred coverage → met groups → batch order. |
| **Truthful 1-Page PDF Tailoring** | One combined writer call (`tailoring-draft-v5`) writes fact-cited bullets and a cover letter while Python renders employers, titles, dates, education, and contacts, enforces a deterministic Document Gate, and auto-fits 1-page Letter PDFs via ReportLab. |
| **Hybrid Auth & Form Filling** | Windowed Patchright driving installed Google Chrome; deterministic prefill + 3-level field policy (legal/PII Python-only, open writing via `FormOpenWriter`, screening options validated against live DOM); bounded 11-tool LangGraph loop (`form-tool-v1`, zero submit tools) backed by opaque `SecretVault` Keychain handles and MCP/IMAP email code retrieval; CAPTCHA pause and fail-closed `SubmissionGate`. |
| **Durable Resume & Resolution** | LangGraph `SqliteSaver` checkpoints support `run --resume` without redoing completed stages; idempotent `submit_attempts` prevents duplicate clicks; built-in `resolve` finishes parked postings and surfaces gap-ranked project/certification suggestions. |

---

## Quick Start

Requires **Python 3.11+** (tested on **3.13**) and [uv](https://docs.astral.sh/uv/). Google Chrome is only needed for permitted browser checks. Use the existing `.venv` for offline verification on this working checkout; the NVIDIA migration and its dependency lock are not activated here.

### NVIDIA trial check

On a build with the NVIDIA client installed, set `NVIDIA_API_KEY` privately, without putting its value in shell history, screenshots or Git. The check sends a fixed synthetic payload and may use provider credits. It takes no résumé or job data. `--help` needs no client credential.

```bash
.venv/bin/python -m job_automation nvidia-check --help
# Run the fixed synthetic check only if you intend to use provider credits:
.venv/bin/python -m job_automation nvidia-check
```

The [NVIDIA trial terms](docs/security.md#2-hard-pii-and-model-data) do not authorize real résumés. Do not provide one to any live model command until an independently approved endpoint and a fail-closed data-use guard are in place.

### One résumé, one command (v1.0 target)

These commands describe the intended workflow, not an available production route through the NVIDIA trial. Even on an approved deployment, a live form can receive files or save answers before final submission. Use the document-only path if you do not intend to fill a form.

```bash
.venv/bin/python -m job_automation start /path/to/resume.pdf
```

Alternatively, run `.venv/bin/python -m job_automation` and drop the résumé path into the first menu. No second search command is needed. The app imports the résumé, searches the configured public Greenhouse boards, ranks matches and prepares at most one application. This route checks documents automatically and does not log in or create accounts.

**On first use:** If work authorization or sponsorship is unconfirmed, only provisional local drafts are possible. No form opens. Confirm your own country-specific facts under **2. View / edit profile** before trying the form path. Denied or expired authorization stops the run.

Handle CAPTCHA prompts in Chrome yourself, then press Enter in the terminal to continue the same run. At the final handoff, review the filled form in Chrome. Press Enter in the terminal to release the browser without submitting. See [search settings and stop conditions](docs/runbook.md#one-command-application).

### Optional: check documents without filling forms

On a verified deployment, use a synthetic résumé and an isolated data directory for testing. Replace the example path and `TOKEN` (the public board slug, not a URL or credential). Check the extracted roles, projects, dates and skills before moving on. Run with no arguments to review or edit the active profile in the interactive menu.

```bash
.venv/bin/python -m job_automation load /path/to/resume.pdf
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --no-form
```

### Optional: target a specific board with an existing profile

On a verified deployment, use only a site and data you have permission to test. `--greenhouse-board TOKEN` selects a public board; `--form-site greenhouse` only filters the destination of application links. `--no-submit` makes the default stop explicit. If no matching posting reaches the form, that run has not tested form filling.

```bash
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --form-site greenhouse --no-submit
```

Check the per-posting result and the report path printed by `run`. The [source inventory](docs/runbook.md#check-which-sources-are-wired-in) distinguishes available discovery routes from upstream site names. See the [runbook](docs/runbook.md) for preflight, retries and safe handling of blocked forms.

## Offline Verification

After setup, run the [contract checks](docs/testing-benchmarks.md) without a live model, employer account or real candidate data. For a quick check of available commands:

```bash
.venv/bin/python -m job_automation --help
.venv/bin/python -m job_automation run --help
```

## Architecture & Project Layout

Domain packages (`candidate`, `skills`, `jobs`, `tailoring`, `forms`, `resolve`) are pure Python + Pydantic with **zero** SQLite, HTTP, LangChain, LangGraph, JobSpy, or Patchright imports. All I/O adapters live under `infrastructure/` and are wired in `entrypoints/bootstrap.py`. Import rules are enforced automatically by [`tests/architecture/test_import_boundaries.py`](tests/architecture/test_import_boundaries.py) and [`tests/architecture/test_langgraph_boundary.py`](tests/architecture/test_langgraph_boundary.py).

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
│   ├── infrastructure/          # Model boundary + versioned prompts, SQLite WAL (0001–0006), ReportLab PDF, Patchright, JobSpy, MCP/IMAP mail, Keychain, locks, JSONL traces
│   └── shared/                  # Errors, IDs, model interfaces and trace schema
└── tests/                       # Contract checks and small synthetic fixtures
```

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
| [docs/prompts.md](docs/prompts.md) | Versioned LLM prompt catalog with caps and concrete input/output examples |
| [docs/testing-benchmarks.md](docs/testing-benchmarks.md) | Offline contract checks, live evaluation plan and evidence requirements |
| [docs/runbook.md](docs/runbook.md) | Preflight checklist, CAPTCHA pauses, form errors, parked jobs, `run --resume`, and safe read-only DB inspection |
| [docs/project-status.md](docs/project-status.md) | Current evidence, v1.0 release criteria and later milestones |
| [docs/known-issues.md](docs/known-issues.md) | Currently open, unresolved issues grouped by pipeline stage |
| [docs/history.md](docs/history.md) | Development diary: actual failures, design tradeoffs, experiments and remaining gaps |

---

## License

MIT License. See [LICENSE](LICENSE).
