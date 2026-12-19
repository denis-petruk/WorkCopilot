# WorkCopilot (`job_automation`)

Local-first job application assistant built as a hexagonal modular monolith in Python. You load your résumé once; WorkCopilot searches public Greenhouse job boards, decides in plain Python which postings you qualify for, writes a fact-checked 1-page résumé and cover letter for each one, fills the application form in Chrome and stops so that **you** click Submit.

## v1 in one paragraph

**v1 runs on NVIDIA Build only and on Greenhouse only.** The goal is one command, `python -m job_automation`: the first time it reads your résumé and asks you to confirm the profile; then it builds the job search from that profile (no title typed), goes through a catalog of public Greenhouse boards, and works through every matching posting in a loop. It stops only when a form needs an answer it does not have, or when a filled form is waiting for your Submit click; after you submit, it opens the next posting. When no matching posting is left, it prints a summary and exits. No model ever gets a submit tool.

The pieces after search (extraction, matching, tailoring, form fill that stops before Submit) work today on NVIDIA. The front of the loop (board catalog, profile-built search) and the loop itself are the v1 roadmap below.

### Where v1 stands (2026-12-19)

| Works today | Planned for v1 |
| --- | --- |
| `load` a résumé (NVIDIA, at most 5 model calls) | Board catalog instead of at most 5 boards per run (45a) |
| Greenhouse search on 1–5 named boards, title typed or taken from the last role | Search built from the profile; location filter that keeps onsite, hybrid and region-wide remote postings (45b) |
| Deterministic matching and ranking, fact-cited tailoring, Document Gate, 1-page PDFs | Years check before extraction, seen-posting history, per-cycle caps (45c) |
| Chrome form fill that stops before Submit; one bad posting parks and the run goes on (`--max-postings 1–3`) | One loop until no matching posting is left (45d) |
| Anonymized run diary for every `load` and `run` | No résumé/letter approval step (45e), Submit detection (45f), inline questions (45g), tab handover for unfillable fields (45h) |

### Current first step

Ticket **45a — board catalog and scalable fetch**. Until 45a lands, the code default provider is still `ollama`; set `LLM_PROVIDER=nvidia` in `.env` (see Quick Start).

## v1 roadmap

Each ticket ships on its own branch with tests and a live check on NVIDIA.

| Ticket | What it adds |
| --- | --- |
| 45 | This docs pass: NVIDIA-only v1, decisions, known issues grouped by ticket |
| 45a | Board catalog (SQLite, dead boards disabled), list boards without job content, fetch a description only for postings that pass the filters, bounded concurrency and backoff; NVIDIA becomes the code default |
| 45b | Search plan from the confirmed profile with 0 model calls (role families, seniority band, exclusions, scopes); one location classifier (country alone, city, "Remote – Canada", "Remote – North America", lists) |
| 45c | Years check before extraction, record of postings already seen (a posting stopped before Submit is never picked again), point lookups, per-cycle caps |
| 45d | One run mode: an outer loop of small run cycles, a bad posting parked in every mode, provider backoff instead of failed postings, exit with a summary when nothing is left |
| 45e | No document approval step; a hard Document Gate flag that survives one revision falls back to the master résumé without a letter |
| 45f | Submit detection after your click (confirmation page or text, `a`/`s`/`p` keys when unclear), `grnh.se` short links, closed-tab handling |
| 45g | Questions asked inline during form fill, three answer levels (legal profile facts, reusable answers, company answers), strict yes/no, numbered options, sponsorship never defaulted |
| 45h | Hand over the Chrome tab with the list of unfilled fields (City type-ahead, missing field), CAPTCHA alert with a skip key |
| 45i | Tailoring quality: requirement meaning over word overlap, timing and location facts, letters that answer the posting |
| 45i2 | Document polish: a full page, a third-person summary, a posting-specific opening, résumé and letter that agree, clean skills |
| 45j | Live evaluation on NVIDIA: intake, matching, tailoring and form metrics plus prompt A/B, with a leak scan of the run diary |
| 45k | One entry point (`python -m job_automation` with no arguments, resumes on its own); JobSpy, the Indeed path and the commands that fed it removed |
| 45l | Simplification: settings only from the environment, no unused helper, module or test; paused features kept frozen |
| 45m | v1 acceptance: one no-argument run across the catalog, final live evaluation, README results |

## Decisions deferred and approaches moved away from

**Paused for v1 (code kept, frozen, not expanded):**
- **Ollama (local) and Groq.** Groq's free tier allows 8,000 tokens per minute, and a multi-page résumé needs more within a single `load`; local `qwen3.5:9b` on this machine is slow and drops profile sections. Both adapters stay behind the same `LLMPort` and come back after v1.
- **Sign-in, registration and email codes** (Keychain, MCP/IMAP mail). Public Greenhouse forms need no account.
- **Other sites** (Lever, Workday, Ashby) and a desktop or web UI.
- **Preparing the next posting in the background** while you review the current form. v1 handles one posting at a time.

**Moved away from:**
- **Three interchangeable providers with Ollama as the default.** v1 is measured and tuned on one provider.
- **Synthetic replay benchmark suites** (removed 2026-12-16): a replayed answer scored perfectly while the live model failed. Quality is measured on live NVIDIA runs instead (45j).
- **JobSpy / Indeed search** and the title typed by hand: replaced by the Greenhouse catalog and the profile-built search (45a, 45b, removal in 45k).
- **Bounded runs without history** (`--max-postings`): replaced by one run mode with history and resume (45d).
- **Approving every résumé and letter by hand:** the Document Gate checks facts in code; you review the filled form before Submit (45e).

**Never changing:** you click Submit; no model gets a submit tool. Legal answers (work authorization, sponsorship, EEO, consent) come from your confirmed profile or from you, never from a model or a guess. Documents never state a fact that is not in your profile.

## Architecture at a glance

```mermaid
flowchart LR
    PDF["Résumé PDF/DOCX"] --> INTAKE["Intake & PII scrubbing<br/>(SQLite WAL)"]
    INTAKE --> PLAN["Search plan from profile<br/>(0 model calls, planned 45b)"]
    PLAN --> SEARCH["Greenhouse board catalog<br/>(public API, planned 45a)"]
    SEARCH --> EXTRACT["JD chunker & extraction<br/>(NVIDIA Build)"]
    EXTRACT --> MATCH["Deterministic eligibility<br/>& W3 ranking"]
    MATCH --> TAILOR["Fact-grounded tailoring<br/>& 1-page PDF"]
    TAILOR --> FORM["Chrome form fill (Patchright)<br/>stops before Submit"]
    FORM --> YOU["You click Submit"]
    YOU --> SEARCH
```

## Engineering highlights

- **Strict hexagonal boundaries:** domain packages (`candidate`, `skills`, `jobs`, `tailoring`, `forms`, `resolve`) are pure Python + Pydantic with no database, HTTP, LangGraph or browser imports, enforced by `tests/architecture/test_import_boundaries.py`.
- **Deterministic first:** eligibility (work authorization, sponsorship, clearance, years, `any_of` skill groups over a cycle-free skill DAG), ranking, the Document Gate and every legal form field are plain Python. The model extracts job requirements and writes prose; it decides nothing.
- **Budgeted model calls:** at most 5 calls per résumé on `load`, 1 extraction call per job description (cached by content hash), at most 4 document calls and 10 form calls per posting, each recorded in a private metadata-only trace.
- **Human in the loop where it matters:** LangGraph `SqliteSaver` checkpoints for resume, an idempotent submit ledger, CAPTCHA pause, and no submit tool for any model.
- **Lean provider layer:** an `httpx` chat-completions adapter with strict `json_schema` output and `json_object` fallback, no vendor SDK.

## Quick start (NVIDIA Build)

Requires **Python 3.11+** (tested on **3.13**), [uv](https://docs.astral.sh/uv/), Google Chrome and an NVIDIA Build API key.

```bash
uv sync --extra test
cp .env.example .env
```

In `.env` set `LLM_PROVIDER=nvidia` and `NVIDIA_API_KEY=...` (optional `NVIDIA_MODEL`, default `nvidia/nemotron-3.5-lightning-30b-a3b`). `.env.example` already sets the provider.

```bash
# Load and confirm your profile
.venv/bin/python -m job_automation load /path/to/resume.pdf
.venv/bin/python -m job_automation profile
.venv/bin/python -m job_automation confirm

# Today: fill the forms of up to 3 postings from one board, each stopping before Submit
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --form-site greenhouse --no-submit --max-postings 3

# Today: documents only, no browser
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --no-form
```

`TOKEN` is the public board slug from a job page URL (`/exampleco/jobs/123` → `exampleco`). On `load`, your résumé address's home country is recorded as authorized to work without sponsorship; check it in `profile`. Details: [runbook](docs/runbook.md).

## Offline verification

```bash
.venv/bin/ruff check src tests
.venv/bin/python -m mypy --config-file pyproject.toml src tests
.venv/bin/python -m pytest -q --tb=short
```

## Project layout

```text
job_automation/
├── README.md                    # Overview, v1 scope and roadmap, quick start
├── CHANGELOG.md                 # Release notes
├── docs/                        # Architecture, decisions, runbook, security, known issues, run diary
├── src/job_automation/
│   ├── __main__.py              # `python -m job_automation` entry
│   ├── entrypoints/             # CLI and terminal menu, bootstrap.py (composition root), AppSettings
│   ├── candidate/               # Candidate aggregate, PII scrubbing, merge, migrations
│   ├── skills/                  # Skill catalog DAG & pure experience resolver
│   ├── jobs/                    # Deduplication, site classifier, matching & ranking
│   ├── tailoring/               # Evidence selection, writer brief, Document Gate
│   ├── forms/                   # Field policy, SubmissionGate, FormService
│   ├── resolve/                 # Parked postings & missing answers
│   ├── orchestration/           # LangGraph run graph & bounded form tool loop
│   ├── infrastructure/          # NVIDIA (and paused Ollama/Groq) adapters, SQLite, PDF, Patchright, search, traces
│   └── shared/                  # Typed errors, IDs, model ports, trace schema
└── tests/                       # Offline contract, architecture and regression tests
```

## Documentation

| Document | Contents |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Layers, package map, the v1 loop, JD context shaping |
| [docs/decisions.md](docs/decisions.md) | Active decisions, why, and what was rejected |
| [docs/runbook.md](docs/runbook.md) | NVIDIA setup, commands, pauses, resume, run diary |
| [docs/security.md](docs/security.md) | What goes to NVIDIA, PII scrubbing, field policy, `SubmissionGate` |
| [docs/known-issues.md](docs/known-issues.md) | Open defects grouped by the v1 ticket that fixes them |
| [docs/run-diary/](docs/run-diary/) | Anonymized per-run entries written by every `load` and `run` |

## License

MIT License. See [LICENSE](LICENSE).
