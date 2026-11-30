# System Architecture & AI Engineering Design

> **Status: legacy as-is design, retained as evidence.** The approved target architecture is [`docs/project/architecture.md`](project/architecture.md) (DDD/Hexagonal modular monolith, one SQLite database, two graphs/workers). This document describes the current five-layer implementation and remains the factual baseline until the migration phases cut over. Do not treat it as target authority.

This document details the architectural boundaries, anti-hallucination verification engine, Apple Silicon (24 GB Unified Memory) execution profile, and tailoring optimization blueprint behind **MCP Job Automation**.

---

## 1. Five-Layer Clean (Hexagonal) Architecture

Most LLM agent repositories couple prompt strings, scraper payloads, PDF formatting, and database calls inside single scripts. Here, strict **inward-pointing dependency boundaries** separate deterministic domain policy from volatile external adapters — and **CI enforces these boundaries via AST inspection** in [`tests/test_architecture_boundaries.py`](../tests/test_architecture_boundaries.py).

```mermaid
flowchart TD
    subgraph Outer["Outer Adapters & Delivery"]
        PRES["presentation/<br/>ReportLabPdfRenderer · CLI"]
        INFRA["infrastructure/<br/>OllamaLLMClient · FileResumeParser<br/>JobSpyScraper · PlaywrightFormDriver · FastMCP"]
        PERS["persistence/<br/>JsonFileCache · JsonApplicationStore"]
    end

    subgraph Core["Application & Domain Core"]
        APP["application/<br/>Use Cases · Outbound Protocol Ports<br/>FewShotPromptTemplates · LangGraph State"]
        DOM["domain/<br/>Candidate · Job · MatchReport · SearchQuery<br/>TailoredResume · CoverLetter · FormFillPlan"]
    end

    PRES --> APP
    INFRA --> APP
    PERS --> APP
    PRES --> DOM
    INFRA --> DOM
    PERS --> DOM
    APP --> DOM
```

### Layer Contracts

| Layer | Responsibility | Allowed Internal Imports | Zero-Dependency Guarantee |
| :--- | :--- | :--- | :--- |
| **`src/domain/`** | Entities, value objects, skill matching, non-overlapping chronology, contextual number/unit/direction validation | `domain.*` only | Zero LLM, network, filesystem, or framework imports |
| **`src/application/`** | Use cases, `typing.Protocol` outbound ports, self-validating `FewShotPromptTemplate` definitions, LangGraph state | `domain.*`, `application.*` | Agnostic to Ollama, JobSpy, ReportLab, or Playwright |
| **`src/infrastructure/`** | Concrete adapters: grammar-constrained `ChatOllama`, `.pdf/.docx/.md/.txt` parser, `JobSpy`, `Playwright`, `FastMCP` | `domain.*`, `application.ports` | Swappable via dependency injection without touching use cases |
| **`src/persistence/`** | SHA-256 content-addressed model cache and canonical-URL application tracker | `domain.*`, `application.ports` | Pure storage adapters; easily testable with `tmp_path` |
| **`src/presentation/`** | Deterministic 1-page ReportLab PDF renderer (with `pypdf` round-trip verification) and CLI composition root | All layers (Composition Root) | Wires concrete adapters into `application` use cases |

---

## 2. Deterministic vs. Probabilistic Division of Labor

A core AI engineering principle of this codebase is **never asking an LLM to compute what deterministic Python can prove**:

1. **Grammar-Constrained Structured Extraction (`infrastructure/ollama_client.py`)**
   - `_strict_json_schema()` rewrites Pydantic JSON Schemas so every object sets `"additionalProperties": false` and lists all extraction keys under `"required"`, while stripping runtime-only fields (`Skill.status`, `Skill.inherited_from`) so the model emits compact `{"name": "..."}` tokens and Pydantic hydrates defaults.
   - `ChatOllama(..., reasoning=False).with_structured_output(strict_schema, method="json_schema")` eliminates chain-of-thought token burn and guarantees valid JSON on the first pass.

2. **Composite Cache Fingerprinting (`application/extraction.py`)**
   - Cached `Candidate` and `Job` extractions are keyed by:
     $$\text{SHA-256}(\text{content\_sha256} \parallel \text{schema\_json} \parallel \text{prompt\_prefix} \parallel \text{model\_name})$$
   - Updating a Pydantic field, tweaking a prompt instruction, or switching models automatically invalidates stale cache entries without manual cache busting.

3. **Conservative Skill Matching & Eligibility Routing (`domain/candidate.py`, `application/matching.py`)**
   - **Confirmed match (`Skill.matches`)**: Exact normalized match or verified initialism (`ML` ↔ `Machine Learning`, `RN` ↔ `Registered Nurse`), explicitly blocking false-positive substrings (`Java` ≠ `JavaScript`) and unheld credentials (`AWS` ≠ `AWS Solutions Architect certification`).
   - **Ambiguous containment (`Skill.is_related`)**: Whole-phrase containment (`SQL` vs `SQL Server`) never auto-qualifies; instead, it caps the decision at `"review"` so the human decides.
   - **Interval-merged chronology (`Candidate.estimated_years_experience`)**: Merges overlapping employment month intervals `[start, end]` before summing so concurrent roles or consulting contracts are never double-counted.

4. **Contextual Anti-Hallucination Guardrails (`domain/tailoring.py`)**
   - Standard string-presence checks fail when an LLM reuses a real number from the résumé in a fabricated claim (e.g., turning *"reduced picking errors by 22%"* into *"managed 22 employees"* or *"increased productivity by 22%"*).
   - `_validate_numbers_in_context()` inspects every generated sentence against the owning role's verified `Outcome` objects, verifying **number existence**, **unit synonym compatibility** (`%` / `percent`, `ms` / `milliseconds`), and **change direction** (`rise` vs `decrease`).
   - Unsupported skills (`not candidate.has_skill(s)`), legal work-authorization claims, and banned clichés trigger a bounded **1-shot repair** (`REPAIR_DOCUMENT_PROMPT`), while omitted confirmed keywords are backfilled deterministically in Python (`ensure_supported_skills`) for **0 tokens**.

5. **Deterministic 1-Page ATS PDF Verification (`presentation/pdf_renderer.py`)**
   - Renders via `DeterministicCanvas` (`invariant=1`), stepping body font sizes (`10.0pt -> 9.0pt`) until page count equals exactly `1`, then re-parses the output bytes with `pypdf` (`verify_pdf_parseable`) to prove critical entities survived layout serialization.

---

## 3. Apple Silicon M5 (24 GB Unified Memory) & Token Optimization Profile

Running local agentic pipelines fast and reliably on a **24 GB Unified Memory Mac (M5)** requires respecting Metal VRAM residency and KV-cache math:

### Unified Memory Budget (24 GB Total)

| Component | Memory Footprint | Engineering Decision |
| :--- | :--- | :--- |
| macOS + WindowServer + Python + Headed Chromium | ~5.5 – 6.5 GB | Leaves **~17.5 GB** safe ceiling for Ollama Metal allocations |
| Single 14B Q4\_K\_M Backbone (`qwen3:14b` / `gemma4:12b`) | ~8.8 – 9.2 GB | Pinning **one** model across `MODEL_EXTRACT`, `MODEL_WRITER`, and `MODEL_FORM` eliminates 9 GB disk-swap stalls between stages |
| Alternative Co-Resident Pair (`8B` Extractor + `12B` Writer) | ~5.0 GB + ~8.0 GB | Fits simultaneously (~13.0 GB) if distinct extractor/writer models are desired |
| KV Cache (`OLLAMA_NUM_CTX=8192`, `q8_0`, Flash Attention) | ~0.4 – 0.7 GB | Avoids the ~4 GB FP16 allocation of a 32k context window while comfortably fitting prompts |

### KV-Cache Prefix Reuse & Token Discipline

- **Static-First Prompt Ordering**: Every `FewShotPromptTemplate` in [`src/application/prompts.py`](../src/application/prompts.py) places static `<principles>` + `<examples>` + `<candidate_context>` **before** per-job `<job_context>`. When tailoring across multiple ranked jobs sequentially with a single `MODEL_WRITER`, Ollama reuses ~80–85% of the prompt's KV-cache prefix in milliseconds.
- **Zero-HTML Browser Inspection**: Instead of feeding 40,000+ tokens of raw ATS DOM markup to an LLM, `PlaywrightFormDriver.extract_fields()` extracts only visible `FormField` records (~150–300 tokens), and `match_standard_field()` answers standard contact/URL/PDF inputs in **0 LLM calls**.

---

## 4. Implemented Tailoring Quality Baseline & Active Roadmap

### 4.1 Implemented Quality & Efficiency Baseline (Verified in `tests/test_pipeline.py`)
1. **Ecosystem Skill Aliases & Weighted Role Ranking (`src/domain/candidate.py`):** Supports punctuated initialisms (`FP&A`, `P&L`, `RN`, `ML`), curated equivalences (`PostgreSQL` ↔ `Postgres`, `Kubernetes` ↔ `K8s`, `Node.js` ↔ `NodeJS`, `REST API` ↔ `RESTful APIs`), and weighted relevance scoring (`3x` required skills, `1x` preferred skills, `+2` quantified outcomes, plus responsibility overlap).
2. **Proof-Anchor Cover Letters & AI-Tell Linter (`src/application/tailoring.py`, `src/domain/tailoring.py`):** Pre-pairs distinct `proof_anchors` across roles/projects, blocks modern LLM clichés (`"thrilled"`, `"seamless"`, `"spearheaded"`, `"testament to"`, `"unique blend"`), enforces `<= 40%` `"I "` sentence starts, and verifies `experience_bullets` keys against `Candidate.experience_keys()`.
3. **Role-Specific Decoding & Compact Contexts (`src/infrastructure/ollama_client.py`, `src/application/tailoring.py`):** Routes `WRITER_TEMPERATURE=0.3` exclusively to `MODEL_WRITER` (`0.0` for `MODEL_EXTRACT` / `MODEL_FORM`), defaults `OLLAMA_NUM_CTX=8192`, omits `missing_required` from writer inputs, and enforces stateful `LangGraph` `Command` + `interrupt()` HITL gates (`configure_email_mcp`, `approve_review_job`, and `review_submission`).
4. **Provider-Routed Read-Only Email MCP (`src/infrastructure/email_mcp_router.py`, `docs/features/email-mcp-router/`):** Dynamically routes ATS verification emails between Gmail (`@gongrzhe/server-gmail-autoauth-mcp` with strict `{"search_emails", "read_email"}` allowlist) and iCloud (`icloud-mcp` with `ICLOUD_ENABLE_WRITES=0` and macOS Keychain storage), keeping credentials strictly out of `JobAgentState`.

### 4.2 Active Next-Stage Roadmap (Execute via [`INSTRUCTIONS.md`](../INSTRUCTIONS.md) & `.agents/skills/`)
Use the 5-stage Context Engineering pipeline (`research-codebase` → `design-feature` → `plan-feature` → `implement-feature` → `run-quality-gates`) for each multi-layer milestone:
1. **JobSpy FastMCP Server (`src/infrastructure/mcp_jobspy_server.py`):** Expose `JobSpyScraper` + `deduplicate_jobs` as a `FastMCP("job-agent-discovery")` server alongside `mcp_browser_server.py`, with offline `fastmcp.Client` contract tests.
2. **LangChain MCP Tool Adapter Wiring (`langchain-mcp-adapters`):** Optional MCP client adapter in `src/infrastructure/` binding both `job-agent-discovery` and `job-agent-browser` FastMCP tools for bounded multi-step exploration while keeping `src/application/` pure.
3. **Bounded Multi-Page ATS Wizard Navigation (`src/infrastructure/playwright_driver.py`):** Safe `"Next / Continue"` step progression (`max_steps = 5`) for multi-screen Workday / SmartRecruiters flows, halting immediately when any `Submit` / `Review & Submit` CTA or anti-bot/login gate appears.
4. **Web UI Run Configuration & Durable Checkpointing (`src/presentation/web_api.py`):** Run options (`resume_id`, `query` or direct posting URL, `results_wanted`, `quota`, `auto_fill`, `new_user`) arrive as validated `RunRequest` JSON, plus optional SQLite checkpoint persistence so interrupted runs can resume across server restarts.
