# WorkCopilot (`job_automation`)

Local-first, single-user job discovery, factual résumé and cover-letter tailoring, and application assistance — built for individual job seekers and engineers who want full local ownership over their career data without uploading personal histories to hosted trackers.

The repository is currently in **Stage 0 — Engineering Foundation**, with the active implementation scoped to the **résumé extraction slice** (`src/job_automation/`) while downstream pipeline stages and the desktop/web UI remain on the roadmap.

## What Works Today

The active slice implements an end-to-end **text → validated `Candidate` model** extraction flow verified on synthetic inputs:

1. **Pre-port input sanitization (`LLMResumeParser`, `resume-extraction-v6`):** [`LLMResumeParser.parse`](src/job_automation/infrastructure/llm/resume_parser.py) rejects blank input, enforces character bounds, redacts hard PII (`[REDACTED_HARD_PII]`) before any model call, and escapes/wraps source text inside `<untrusted_resume_data>` tags.
2. **Typed `LLMPort` invocation:** Prompts and Pydantic schemas flow through the [`LLMPort`](src/job_automation/shared/llm.py) protocol (`LLMRequest`, `LLMResult`, and typed error contracts such as `LLMSchemaError`, `LLMTimeout`, and `LLMContextOverflow`). Runtime calls target local Ollama via `OllamaLLMAdapter`, while offline tests inject a typed fake `LLMPort`.
3. **Structured validation & targeted recovery:** Model output is validated against `ResumeExtraction` (with at most one targeted recovery pass via `ResumeSectionRecovery` if visibly labeled sections are missing) and normalized.
4. **Deterministic `Candidate` mapping:** [`map_candidate`](src/job_automation/candidate/extraction.py) maps extracted fields into the Pydantic [`Candidate`](src/job_automation/candidate/models.py) domain model with deterministic IDs (`stable_id`) and explicit-vs-omitted provenance preservation, covered by [`tests/test_candidate_extraction.py`](tests/test_candidate_extraction.py) and [`tests/test_llm_resume_parser.py`](tests/test_llm_resume_parser.py).

**Current prototype limits:** The active slice covers résumé extraction and domain mapping only. SQLite persistence, FastAPI/SSE endpoints, LangGraph workflow workers, Playwright browser automation, an installed `job-agent` CLI, and the React/Electron frontend UI are **not** present in the active tree yet.

## Engineering Highlights

- **Strict static typing & schema enforcement:** Configured in [`pyproject.toml`](pyproject.toml) with strict `mypy --no-incremental` and the `pydantic.mypy` plugin (`init_typed`, `init_forbid_extra`, `warn_required_dynamic_aliases`), alongside Ruff linting (`E`, `F`, `I`, `UP`, `B`).
- **Offline synthetic characterization suite:** [`tests/test_llm_resume_parser.py`](tests/test_llm_resume_parser.py) and [`tests/test_candidate_extraction.py`](tests/test_candidate_extraction.py) exercise the parser and mapper with an in-memory typed fake `LLMPort` — zero network calls or running model server required.
- **Prompt-injection & hard-PII guardrails:** Hard PII is stripped before crossing the `LLMPort` boundary (and from model output), and untrusted résumé text is escaped and isolated in `<untrusted_resume_data>` blocks with explicit grounding rules.
- **Locked `uv` CI with fail-closed UI guard:** [`.github/workflows/ci.yml`](.github/workflows/ci.yml) checks `uv.lock` (`uv lock --check`), syncs locked test dependencies on Python `3.11` and `3.12`, runs compile, test, lint, and typecheck gates, and enforces a fail-closed `FRONTEND_EXPECTED` check while the UI is parked.

## Try It / Verification

**Supported Python:** `>=3.11` (verified on Python `3.11`, `3.12`, and `3.13`).

Install the locked test environment from the repository root:

```bash
uv sync --locked --extra test
```

Run the reproducible offline verification suite (no running Ollama instance or network access required):

```bash
uv run --no-sync python -m compileall -q src tests
uv run --no-sync pytest -q --tb=short
uv run --no-sync ruff check src tests
uv run --no-sync mypy --config-file pyproject.toml --no-incremental src tests
```

Or using the synced `.venv` directly:

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/pytest -q --tb=short
.venv/bin/ruff check src tests
.venv/bin/mypy --config-file pyproject.toml --no-incremental src tests
```

Expected test result: `9 passed`.

## Future Additions

Following Stage 0 (`Engineering Foundation`), the approved roadmap expands the modular monolith across sequential stages:

- **Stage 1 — Resume Intake & Candidate:** Separate extraction DTOs from domain mapping, introduce `PersonalInfo` and `ApplicationProfile`, and add non-erasing candidate merge workflows.
- **Persistence & Skill Catalog:** Native `sqlite3` storage (WAL mode, versioned migrations) and canonical skill catalog with qualification resolution.
- **Job Discovery & Matching:** Cross-provider job search normalization, deduplication, and deterministic compatibility scoring and gap analysis.
- **Factual Tailoring:** Evidence-grounded résumé and cover-letter tailoring with strict anti-fabrication guarantees.
- **Application Workers & Playwright:** Browser form automation with deterministic blocker policies and fail-closed human submission controls.
- **Workflow Orchestration, API & UI:** LangGraph run coordination, FastAPI REST/SSE presentation, `job-agent` CLI, and a React/TypeScript/Electron desktop shell.

## License

MIT License — see [`LICENSE`](LICENSE).
