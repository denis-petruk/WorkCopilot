<p align="center">
  <img src="docs/assets/hero_banner.svg" alt="MCP Job Automation — Local-first AI engineering in 5-layer Clean Architecture. Evidence-grounded résumés, cover letters, and ATS form assist." width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.11%2B-173c32?style=flat-square&logo=python&logoColor=e3f68c" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/architecture-5--Layer%20Clean-173c32?style=flat-square" alt="5-Layer Clean Architecture" />
  <img src="https://img.shields.io/badge/inference-Ollama%20Local--First-356254?style=flat-square" alt="Ollama Local-First" />
  <img src="https://img.shields.io/badge/orchestration-LangGraph%20%2B%20FastMCP-356254?style=flat-square" alt="LangGraph + FastMCP" />
  <img src="https://img.shields.io/badge/license-MIT-173c32?style=flat-square" alt="MIT License" />
</p>

# MCP Job Automation

**A local-first AI job search, evidence-grounded résumé/cover-letter tailoring, and human-in-the-loop ATS form-assistance engine built in strict 5-Layer Clean Architecture.**

Most AI job-application tools fail in three ways: they upload private career data to third-party APIs, they assume every user is a software developer, and they hallucinate skills, inflate metrics, or emit unmistakable LLM clichés. **MCP Job Automation** solves all three — supporting **any profession** (healthcare, skilled trades, finance & accounting, operations, architecture, education, marketing, and engineering) with 100% local **Ollama** inference (tuned for **24 GB Apple Silicon**) surrounded by **deterministic Python domain verification**.

---

## End-to-End Pipeline

```mermaid
flowchart LR
    A["Master Résumé<br/>(.pdf / .docx / .md / .txt)"] --> B["Structured Extraction<br/>(Ollama JSON Schema +<br/>SHA-256 Cache)"]
    Q["Plain-English Query<br/>+ Candidate Defaults"] --> C["Discovery & Dedup<br/>(JobSpy: Indeed / LinkedIn)"]
    C --> D["Job Extraction &<br/>1–100 Eligibility Gate"]
    B --> D
    D -->|apply / review| E["Evidence Selection &<br/>Tailored Drafting"]
    E --> F["Contextual Verification<br/>(Unit + Direction + Skills)<br/>& 1-Shot Repair"]
    F --> G["Deterministic 1-Page<br/>ATS PDF + pypdf Check"]
    G --> H["Playwright + FastMCP<br/>Form Assist &<br/>LangGraph HITL Review"]
```

---

## Why This Project Stands Out

| Engineering Pillar | How It Works | Source |
| :--- | :--- | :--- |
| **AST-Enforced Clean Architecture** | Five inward-pointing layers (`domain` ← `application` ← `infrastructure` / `persistence` / `presentation`). CI parses every Python AST to block outward dependency leaks. | [`test_pipeline.py`](tests/test_pipeline.py) · [`ports.py`](src/application/ports.py) |
| **Grammar-Bound Local Structured Outputs** | `_strict_json_schema()` enforces `"required"` + `"additionalProperties": false` across nested Pydantic models while stripping runtime-only fields and disabling reasoning token burn (`reasoning=False`). | [`ollama_client.py`](src/infrastructure/ollama_client.py) |
| **Contextual Metric & Fact Verification** | Validates not just whether a number exists in the résumé, but that every sentence preserves the verified `Outcome`'s **unit** (`%`, `ms`, `hours`) and **change direction** (`decrease` vs `rise`), while rejecting unconfirmed skills and legal claims. | [`domain/tailoring.py`](src/domain/tailoring.py) · [`application/tailoring.py`](src/application/tailoring.py) |
| **Cross-Industry Matching & Chronology** | Built for healthcare, trades, finance, operations, and tech alike: handles punctuated initialisms (`FP&A`, `P&L`, `RN`, `ML`), `OR` license clauses (`Red Seal or ...`, `BLS`), vocational/diploma/degree tiers, clinical/trade seniority (`Staff Nurse` ≠ L6 `Staff Engineer`, `Apprentice`, `Journeyperson`), and non-overlapping employment intervals. | [`domain/candidate.py`](src/domain/candidate.py) · [`domain/search.py`](src/domain/search.py) |
| **Composite Cache Fingerprinting** | Hashes `content_sha256 + schema_json + prompt_prefix + model_name` so prompt or Pydantic schema edits invalidate stale cache hits automatically. | [`application/extraction.py`](src/application/extraction.py) · [`json_cache.py`](src/persistence/json_cache.py) |
| **Deterministic 1-Page ATS PDF Engine** | Renders clean `ReportLab` typography (`DeterministicCanvas`), steps body font sizes (`10.0pt → 9.0pt`) to guarantee a single page, and re-parses output bytes with `pypdf` to prove ATS readability. | [`pdf_renderer.py`](src/presentation/pdf_renderer.py) |
| **Zero-HTML Browser Assist & HITL Safety** | Extracts compact visible `FormField` records (~200 tokens instead of 40k+ HTML tokens), maps standard contact/PDF slots in 0 LLM calls, and pauses before submission via LangGraph `interrupt()`. | [`domain/application.py`](src/domain/application.py) · [`form_filler.py`](src/application/form_filler.py) |

---

## Repository Structure

```text
mcp-job-automation/
├── src/
│   ├── domain/                  # Pure business rules & Pydantic v2 entities (0 external deps)
│   │   ├── candidate.py         # Person-first Candidate, Skill matching, interval-merged years
│   │   ├── job.py               # Structured Job, Compensation & OR-alternative qualifications
│   │   ├── matching.py          # MatchReport (1–100 score + apply / review / no-apply)
│   │   ├── search.py            # SearchQuery discipline & seniority filtering rules
│   │   ├── tailoring.py         # TailoredResume & CoverLetter contextual fact/style validators
│   │   ├── application.py       # FormField, FieldAnswer, FormFillPlan & ApplicationRecord
│   │   └── text.py              # Shared canonical text normalization
│   │
│   ├── application/             # Use cases, Protocol ports, few-shot prompts & workflow state
│   │   ├── ports.py             # Outbound Protocols (LLM, Scraper, Parser, Cache, PDF, Browser)
│   │   ├── prompts.py           # Static-prefix LangChain FewShotPromptTemplates (6 stages)
│   │   ├── examples.py          # Self-validated synthetic few-shot examples
│   │   ├── extraction.py        # Candidate & Job extraction with composite SHA-256 caching
│   │   ├── discovery.py         # Query parsing, vacancy-preserving cross-board deduplication
│   │   ├── matching.py          # 7-gate eligibility evaluation & job ranking
│   │   ├── tailoring.py         # Deterministic evidence selection, 0-token skill backfill & repair
│   │   ├── form_filler.py       # 0-token field mapper, EEO/legal gate + batched Ollama Q&A
│   │   └── orchestrator.py      # Stateful LangGraph pipeline with Command routing & HITL interrupt()
│   │
│   ├── infrastructure/          # External adapters implementing application.ports
│   │   ├── ollama_client.py     # ChatOllama client with strict JSON Schema enforcement
│   │   ├── resume_parser.py     # Universal .pdf / .docx / .md / .txt decoder + URI extraction
│   │   ├── jobspy_scraper.py    # Indeed & LinkedIn adapter via python-jobspy
│   │   ├── playwright_driver.py # Persistent headed Chromium ATS form driver (zero-HTML inspection)
│   │   └── mcp_browser_server.py# FastMCP browser tool server (omits submit tool by design)
│   │
│   ├── persistence/             # Local disk storage adapters
│   │   ├── json_cache.py        # SHA-256 content-addressed Pydantic JSON cache
│   │   └── application_store.py # Canonical-URL application status store
│   │
│   └── presentation/            # Delivery mechanisms & composition root
│       ├── pdf_renderer.py      # Deterministic 1-page ReportLab renderer + pypdf verifier
│       └── web_api.py           # `job-agent` loopback web UI entrypoint
│
├── AGENTS.md                    # Always-on Antigravity workspace rules & safety gates
├── .agents/skills/              # On-demand Antigravity skills (design, slice, MCP/LangGraph, review)
├── standards/                   # Topic-scoped guardrails (Clean Arch, Ollama, LangGraph, MCP, Safety)
├── docs/
│   ├── architecture.md          # Deep-dive architecture, M5 memory math & active roadmap
│   ├── agentic_workflow.md      # Antigravity agentic development workflow & prompting guide
│   ├── lab_plan.md              # Module-by-module engineering reference notes
│   └── assets/hero_banner.svg   # Project header graphic
├── tests/
│   └── test_pipeline.py         # Offline suite: matching, chronology, guardrails, PDF & AST rules
├── .github/workflows/ci.yml     # Matrix CI (Python 3.11 & 3.12): Ruff lint + Pytest
├── .env.example                 # Local Ollama configuration tuned for 24 GB Apple Silicon
└── pyproject.toml               # PEP 621 package metadata, scripts & Ruff/Pytest config
```

---

## Hardware & Token Efficiency (Apple Silicon 24 GB RAM)

Designed to run smoothly alongside macOS and headed Chromium on a **24 GB Unified Memory Mac (M5)** without swap thrashing:

- **Single-Backbone Residency (~9 GB VRAM)**: Sharing one quantized 14B model (e.g., `qwen3:14b` Q4\_K\_M) across extraction, writing, and form Q&A avoids 9 GB disk reloads between pipeline stages.
- **KV-Cache Prefix Ordering**: Static instructions, synthetic examples, and `<candidate_context>` precede `<job_context>` in every prompt ([`prompts.py`](src/application/prompts.py)), allowing Ollama to reuse ~80–85% of prompt prefill across consecutive jobs.
- **Right-Sized Context (`OLLAMA_NUM_CTX=8192`)**: Coupled with `OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0`, KV memory stays under ~0.7 GB instead of ~4 GB at 32k context.

---

## Quickstart

### 1. Install Dependencies

Requires **Python 3.11+** and a local [**Ollama**](https://ollama.com) server:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[test]"
cp -n .env .env
```

*(Optional — when working on the Playwright & FastMCP browser labs)*:

```sh
python -m pip install -e ".[browser]"
playwright install chromium
```

### 2. Pull a Local Model & Configure `.env`

```sh
ollama pull qwen3:14b
```

Verify `.env` points to your installed Ollama tag:

```dotenv
OLLAMA_HOST=http://127.0.0.1:11434
MODEL_EXTRACT=qwen3:14b
MODEL_WRITER=qwen3:14b
MODEL_FORM=qwen3:14b
OLLAMA_TEMPERATURE=0
WRITER_TEMPERATURE=0.3
OLLAMA_NUM_CTX=8192
```

### 3. Build the Web UI and Launch `job-agent`

Build the React bundle once (or run `npm run dev` inside `frontend/` for watch mode while developing), place your master résumé (`.pdf`, `.docx`, `.md`, or `.txt`) inside `data/`, then launch the local server:

```sh
cd frontend && npm install && npm run build && cd ..
job-agent
open http://127.0.0.1:8765
```

`job-agent` takes **no flags** and binds `127.0.0.1:8765` only (override with `JOB_AGENT_WEB_PORT`, validated `1..65535`). Any CLI argument prints usage and exits `2`. `JOB_AGENT_TEST_LANE=1 job-agent` runs the synthetic lane (`FakeAtsBrowser` only — no live ATS is touched).

The UI walks you through:
1. Selecting your master résumé from `data/` and entering a search query or pasting a direct `https://` job posting URL.
2. Discovering & deduplicating live postings via `JobSpy`, scoring eligibility (`apply` / `review` / `no-apply`), and pausing on borderline `review` matches for approval.
3. Generating verified 1-page tailored résumé (and optional cover letter) PDFs under `output/<company>_<title>/`.
4. *(When browser assist is enabled)* Opening the posting in persistent headed Chromium via Playwright, filling verified fields & uploading PDFs, flagging EEO/legal/unknown inputs, and **stopping via LangGraph `interrupt()`** so you review and click **Submit** manually in the browser before marking the job `applied` or `skipped`.

### 4. Run Lint & Offline Verification Suite

All domain, prompt, repair, PDF parseability, FastMCP, LangGraph `interrupt()`, and Clean Architecture AST boundary tests run completely offline in `<1s`:

```sh
.venv/bin/ruff check src tests
.venv/bin/python -m pytest -q
```

---

## Documentation & Agentic Workspace

- **[Antigravity Agentic Workflow](docs/agentic_workflow.md)** — How [`AGENTS.md`](AGENTS.md), [`.agents/skills/`](.agents/skills/), [`standards/`](standards/), and isolated subagent windows power low-token autonomous development.
- **[System Architecture & Active Roadmap](docs/architecture.md)** — Layer contracts, anti-hallucination math, 24 GB Apple Silicon memory profile, and next-stage MCP/ATS enhancements.

---

## License

Released under the [MIT License](LICENSE).
