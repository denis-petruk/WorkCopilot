# WorkCopilot (`job_automation`)

WorkCopilot is a local-first tool for individual job seekers who want to organize their career history, maintain a canonical skill graph, and reuse verified facts in future applications. The current prototype covers **Stage 1 — Resume Intake & Candidate (`schema_version = 2`)** and **Stage 2 — Skill Catalog & Qualification Resolution**.

## What Works Today

The intake and skill-intelligence workflow turns a résumé file into a versioned local `Candidate` record (`schema_version = 2`) and resolves skill qualifications deterministically against an industry-neutral catalog. The [intake workflow tests](tests/test_intake_workflow.py) and [skill catalog and resolver tests](tests/test_skill_catalog_and_resolver.py) exercise the full path offline with a fake model and a temporary database:

1. **Document decoding:** The [document decoder](src/job_automation/infrastructure/documents/decoder.py) reads TXT, Markdown, PDF, or DOCX within byte and page limits. Scanned PDFs require OCR before intake.
2. **Privacy-first single-call extraction:** The [intake service](src/job_automation/candidate/service.py) extracts and scrubs local contacts, the 6-field `Location`, and hard PII (including URL-span protection so numeric suffixes in `https://` links remain intact) before model calls. Date of birth and country-scoped work authorizations stay local via upfront facts. [The parser](src/job_automation/infrastructure/llm/resume_parser.py) runs `resume-extraction-v8` with one primary semantic call via `LLMPort` / LangChain [ChatOllama](src/job_automation/infrastructure/llm/ollama.py) and bounded technical retries.
3. **Deterministic validation, v1→v2 upgrade, and SQLite CAS persistence:** [Validation and mapping](src/job_automation/candidate/extraction.py) recover misplaced prose into ordered `highlights`, verify link URLs against source text, derive `is_current` and education completion status in Python, and link `CandidateSkill` mentions across positions, projects, education, and credentials. Original files remain in private local storage while [SQLite](src/job_automation/infrastructure/storage/candidate_repo.py) persists structured facts with optimistic revision checks (CAS), merges revisions via [stable identity rules](src/job_automation/candidate/merge.py), and deterministically [upgrades legacy v1 records on read](src/job_automation/candidate/migration.py).
4. **Masked CLI review and confirmation:** The [intake CLI](src/job_automation/intake_cli.py) exposes `upfront`, `ingest`, `review`, `confirm`, and `status`, masking `street`, `unit`, `postal_code`, email, phone, DOB, and work authorizations. Blocking gaps and ambiguities surface for human resolution, and a candidate reaches `ready` only after explicit confirmation of the saved revision.
5. **Skill catalog and deterministic qualification resolution:** [Stage 2 migration `0002`](src/job_automation/infrastructure/storage/migrations/0002_stage2_skill_catalog.sql) and the [SQLite skill repository](src/job_automation/infrastructure/storage/skill_repo.py) persist an industry-neutral [skill catalog](src/job_automation/skills/models.py) seeded with aliases (`ML` → `Machine Learning`, `Postgres` → `PostgreSQL`) and cycle-free directed relations (`equivalent_to`, `implies`, `related_to`). The [skill service](src/job_automation/skills/service.py) supports optional bounded `ChatOllama` relation proposal (`enrich-skills` via [the skill relation proposer](src/job_automation/infrastructure/llm/skill_relation_proposer.py)) outside the resolver, filtering unknown skills, self-loops, and cycles before persistence without mutating `Candidate`. The pure [qualification resolver](src/job_automation/skills/resolver.py) (`resolve-skill`, `catalog-list`) runs with zero DB/LLM/I/O calls, computes non-overlapping dated `Position` + `Project` interval unions, reports conservative undated bounds, counts `0` professional years from education/credentials, and never interrogates the user about missing skills.

**Prototype limits:** The prototype supports one local candidate and runs through `python -m job_automation.intake_cli`. The offline test suite uses a typed fake `LLMPort`, while live extraction and skill-relation proposal require a local Ollama instance. Job discovery (`JobSpy`) and `JobPreferences`, job extraction and compatibility ranking, factual tailoring, browser automation, FastAPI/SSE, the installed `job-agent` command, and the desktop UI remain on the roadmap.

## Engineering Highlights

- **Strict hexagonal and domain boundaries:** The [candidate domain](src/job_automation/candidate/models.py) and [skill domain](src/job_automation/skills/models.py) are pure Pydantic models (`skills/models.py` has zero `candidate` imports; `skills/resolver.py` has zero DB/LLM/I/O imports; LangChain `ChatOllama` is isolated strictly to [the Ollama adapter](src/job_automation/infrastructure/llm/ollama.py)). The [composition root](src/job_automation/bootstrap.py) wires concrete adapters, and [import boundary tests](tests/test_import_boundaries.py) enforce dependency direction and forbid deferred/retired symbols.
- **Native SQLite WAL, FK, forward migrations, and v1→v2 upgrade:** [Storage tests](tests/test_intake_storage.py) verify forward migrations (`0001` and `0002`), file containment, restart recovery, deterministic `v1 -> v2` upgrades, and CAS revision checks that reject stale edits.
- **Offline verification and strict typing:** [CI](.github/workflows/ci.yml) verifies `uv.lock` and runs `compileall`, offline `pytest`, `ruff`, and strict `mypy` with `pydantic.mypy` on Python 3.11 and 3.12. [Privacy tests](tests/test_dates_and_privacy.py) and [skill catalog tests](tests/test_skill_catalog.py) run strictly offline with synthetic fixtures.

## Try It / Verification

Use Python 3.11 or later. From the repository root, install the locked test environment:

```bash
uv sync --locked --extra test
```

Run the offline checks. The tests need no running Ollama instance and are expected to report `199 passed`:

```bash
uv run --no-sync python -m compileall -q src tests
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --no-sync python -m pytest -q --tb=short -p no:cacheprovider
uv run --no-sync ruff check src tests
uv run --no-sync mypy --config-file pyproject.toml --no-incremental src tests
uv run --no-sync python -m job_automation.intake_cli --help
```

## Future Additions

- **Job discovery and preferences:** `JobSpy` discovery, `JobPreferences`, posting extraction, and cross-provider deduplication.
- **Compatibility ranking:** Administrative eligibility separation and weighted compatibility scoring.
- **Factual tailoring:** Résumé and cover-letter tailoring grounded in confirmed candidate facts.
- **Application assistance:** Browser form automation with human verification and fail-closed submission controls.
- **Workflow, API, and desktop UI:** Workflow coordination, a local FastAPI/SSE backend, an installed `job-agent` command, and a React/TypeScript/Electron desktop shell.

## License

MIT License. See [LICENSE](LICENSE).
