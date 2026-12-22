# WorkCopilot (`job_automation`)

Applying for jobs means reading hundreds of postings, rewriting the same résumé and retyping the same form answers. WorkCopilot does that work on your machine: it reads public Greenhouse job boards through their public Job Board API, decides in plain Python which postings you actually qualify for, writes a fact-checked one-page résumé and cover letter for each, and fills the application form in Chrome. At the start of each run you choose who clicks Submit: you, after reviewing each filled form (the default), or the app, once per completely filled form.

An LLM (NVIDIA Build) reads job descriptions and writes prose; every eligibility rule and every legal answer (work authorization, sponsorship, EEO, consent) is decided by deterministic code or by you, never by a model.

**Privacy:** your résumé text and the job descriptions are scrubbed of personal identifiers before they are sent to NVIDIA's API; hard identifiers and legal answers never reach a model. Everything else stays in local SQLite. See [security](docs/security.md).

## v1: one command, one posting at a time

**v1 runs on NVIDIA Build and Greenhouse only.** The goal is one command, `python -m job_automation`. The first time, it reads your résumé and asks you to confirm the profile. Then it builds the search from that profile (no title to type), goes through a catalog of public Greenhouse boards and works through eligible postings one at a time. It stops only when a form needs an answer it does not have, or, in manual mode, when a filled form is waiting for your Submit; after the submission it opens the next posting. When nothing eligible is left, it prints a summary and exits.

### Where v1 stands (2026-12-19)

| Built and working on NVIDIA | Next |
| --- | --- |
| Résumé intake in at most 5 model calls, with PII scrubbing | A search built from your profile; a location filter that keeps onsite, hybrid and region-wide remote postings |
| Greenhouse search over a shipped catalog of 294 boards, the only search source; descriptions downloaded only at the job-description step | A years check before any model call; no posting handled twice |
| Deterministic eligibility and ranking | One run that loops until nothing eligible is left |
| Fact-cited tailoring, a Document Gate, one-page PDFs | No approval step for documents; questions asked inline |
| Form fill in Chrome; one bad posting parks and the run goes on | A Submit mode chosen at the start of each run (today it is a stored setting); your own Submit click detected |
| Anonymized run diary for every run | |

**Current first step:** build the search from your profile and fix the location filter (ticket 45b). The board catalog (45a) and the removal of the JobSpy/Indeed search (45a2) have landed: Greenhouse is the only search source, `run` without `--greenhouse-board` searches the catalog, and NVIDIA Build is the code's default provider.

## Roadmap to v1

Each step ships on its own branch with tests and a live check on NVIDIA.

| Milestone | Result | Ticket |
| --- | --- | --- |
| Scope | v1 is NVIDIA only, Greenhouse only, with Submit as your choice per run | 45 |
| Reach | Done: 294 catalog boards instead of 5; descriptions downloaded only for postings that pass the filters | 45a |
| Lean code | Done: the JobSpy/Indeed search and its scraping dependency removed | 45a2 |
| Relevance | The search comes from your profile; Canadian onsite, hybrid and North-America remote postings are no longer dropped | 45b |
| Cost | Postings you cannot qualify for cost 0 model calls; no posting is handled twice | 45c |
| Autonomy | One run loops in small capped cycles until nothing eligible is left | 45d |
| Resilience | Rate limits pause instead of failing; Ctrl-C and crashes resume; checks never touch real history | 45d2 |
| No approvals | Checked documents go straight to the form; the original résumé is the fallback | 45e |
| Submit mode | One question per run: you click Submit, or the app clicks once per complete form; your click is detected and the next posting opens | 45f |
| Fewer stops | Each missing answer is asked once, inline, and reused; sponsorship is never guessed | 45g |
| Hand-over | Fields the app cannot fill are handed to you in the open tab | 45h |
| Quality | Letters answer what each posting asks; true rewritten bullets survive the fact check | 45i |
| Polish | A full page, a strong summary, a specific opening, résumé and letter that agree | 45i2 |
| Evaluation | Every live run measured per stage (quality, calls, tokens, latency), with prompt A/B and a privacy check | 45j |
| One app | `python -m job_automation` is the only command you need (28 commands → 4) | 45k |
| Simplicity | Only the code v1 uses; every setting from the environment | 45l |
| Acceptance | One real run with measured results, a demo, trade-offs and limits here | 45m |

## Decisions deferred and approaches moved away from

**Paused for v1 (code kept, frozen, not expanded):**
- **Ollama (local) and Groq.** Groq's free tier allows 8,000 tokens per minute, and a multi-page résumé needs more within a single `load`; a local 9B model on this machine is slow and drops profile sections. Both adapters stay behind the same `LLMPort` and come back after v1.
- **Sign-in, registration and email codes** (Keychain, MCP/IMAP mail). Public Greenhouse forms need no account.
- **Other sites** (Lever, Workday, Ashby) and a desktop or web UI.
- **Preparing the next posting in the background** while you review the current form. v1 handles one posting at a time.

**Moved away from:**
- **Three interchangeable providers with Ollama as the default.** v1 is measured and tuned on one provider.
- **Synthetic replay benchmark suites** (removed 2026-12-16): a replayed answer scored perfectly while the live model failed. Quality is measured on live runs instead.
- **JobSpy / Indeed search** (removed) and typing a title by hand: replaced by the Greenhouse catalog and the profile-built search.
- **Bounded runs without history** (`--max-postings`): replaced by one run with history and resume.
- **Approving every résumé and letter by hand:** the Document Gate checks facts in code; you review the filled form before Submit.

**Never changing:** no model gets a submit tool, and the app never submits without your choice of mode for that run. Legal answers come from your confirmed profile or from you, never from a model or a guess. Documents never state a fact that is not in your profile.

## Architecture at a glance

```mermaid
flowchart LR
    PDF["Résumé PDF/DOCX"] --> INTAKE["Intake & PII scrubbing<br/>(≤ 5 calls per résumé)"]
    INTAKE --> PLAN["Search plan from profile<br/>(0 calls)"]
    PLAN --> SEARCH["Greenhouse board catalog<br/>(public Job Board API)"]
    SEARCH --> EXTRACT["Requirement extraction<br/>(1 call per description, cached)"]
    EXTRACT --> MATCH["Eligibility & ranking<br/>(0 calls, plain Python)"]
    MATCH --> TAILOR["Fact-checked résumé & letter<br/>(≤ 4 calls per posting)"]
    TAILOR --> FORM["Form fill in Chrome<br/>(≤ 10 calls, no submit tool)"]
    FORM --> YOU["Submit: you, or the app<br/>(mode chosen per run)"]
    YOU --> SEARCH
```

Every model call is counted against these budgets and recorded in a private, metadata-only trace. Details: [architecture](docs/architecture.md).

## Engineering highlights

- **Models extract and write; code decides.** Work authorization, sponsorship, clearance, years of experience and required skill groups are checked in Python against a skill graph, so an eligibility decision is reproducible and never a model's guess.
- **Every claim is traceable.** Each tailored résumé bullet cites a fact from your confirmed profile, and a Document Gate in code checks the résumé and letter against that profile before any file is written.
- **Cost is designed, not observed.** Fixed per-stage call budgets, content-hash caching of extractions, and (next) a years check that rejects postings before any call.
- **Safety by construction.** No model is given a submit tool; automatic Submit is an explicit per-run choice, goes through a once-only gate and skips any form with an open question; legal fields and hard identifiers never reach a model; a CAPTCHA pauses the run for you instead of being bypassed.
- **Clean boundaries.** Domain packages are plain Python and Pydantic with no database, HTTP, LangGraph or browser imports, enforced by an architecture test; LangGraph checkpoints in SQLite let an interrupted run resume.
- **Small provider layer.** One `httpx` chat-completions adapter with strict JSON-schema output, no vendor SDK.

## Use it from your browser (no terminal needed)

Install [uv](https://docs.astral.sh/uv/) and Google Chrome, download this repository, then double-click `Start WorkCopilot.command` (macOS) or `start-workcopilot.sh` (Linux). On Windows, `Start WorkCopilot.bat` runs it inside WSL; native Windows is not supported. From a terminal the same page is `python -m job_automation web`.

The page takes you through the NVIDIA key, your résumé and facts, the search, and every decision. It has no submit button: you click Submit yourself in the Chrome window.

![Approving a résumé and letter](docs/images/web-review.png)
![A filled form waiting for your Submit click](docs/images/web-handoff.png)

## Quick start (NVIDIA Build)

Requires **Python 3.11+** (tested on **3.13**), [uv](https://docs.astral.sh/uv/), Google Chrome and an NVIDIA Build API key.

```bash
uv sync --extra test
cp .env.example .env
```

In `.env` set `NVIDIA_API_KEY=...` (optional `NVIDIA_MODEL`, default `nvidia/nemotron-3.5-lightning-30b-a3b`). NVIDIA Build is the default provider; `LLM_PROVIDER` is only needed to pick a paused one.

```bash
# Load and confirm your profile
.venv/bin/python -m job_automation load /path/to/resume.pdf
.venv/bin/python -m job_automation profile
.venv/bin/python -m job_automation confirm

# Today: fill the forms of up to 3 postings from one board, each stopping before Submit
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --form-site greenhouse --no-submit --max-postings 3

# Today: documents only, no browser, searching the whole board catalog
.venv/bin/python -m job_automation run --title "Software Engineer" --location CA --no-form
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
