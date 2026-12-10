# WorkCopilot (`job_automation`)

WorkCopilot is a local-first tool for individual job seekers who want to organize their career history, maintain a canonical skill graph, search job boards against saved preferences, and extract structured job requirements for verified applications. It runs the whole path locally: résumé intake, job search and matching, document tailoring, form filling up to a final review before submission, and resolution of parked postings.

## Current Project State

| Stage | Status |
|---|---|
| Intake, skill catalog, job search, requirement extraction | on `main`, offline tests and CI green |
| Matching and routing (`bench 02-match`) | on `main`; live benchmark on Ollama not yet recorded |
| Document tailoring and review (`bench 03-tailor`) | on `main`; live writer prompt not yet checked |
| Forms, accounts and submission with final review (`bench 04-forms`) | on `main`; real ATS sites not yet verified |
| Parked-posting resolution and recommendations (`bench 05-resolve`) | on `main` |
| Single run driver `python -m job_automation run` (`bench 07-run`) | on `main`; first live run: all 21 postings failed extraction, fix in progress |

In progress: clearer form error reasons, fewer personal-data false positives in postings, and keeping line breaks in job descriptions so line-numbered requirement evidence works on live postings.

How to run: install below, copy `.env.example` to `.env`, then `python -m job_automation run --max-postings 10`. Offline checks: `pytest -q` and `python -m job_automation.bench all`.

## What Works Today

The intake, skill-intelligence, and job-search workflow turns a résumé file into a versioned local `Candidate` record (`schema_version = 3`), resolves skill qualifications deterministically against an industry-neutral catalog, discovers and deduplicates public postings against saved `JobPreferences`, and extracts evidence-backed job requirements. The [intake workflow tests](tests/test_intake_workflow.py), [skill catalog and resolver tests](tests/test_skill_catalog_and_resolver.py), [job search workflow tests](tests/test_job_search_workflow.py), and [job requirements tests](tests/test_job_requirements.py) exercise the full path offline with typed fakes and a temporary database:

1. **Document decoding:** The [document decoder](src/job_automation/infrastructure/documents/decoder.py) reads TXT, Markdown, PDF, or DOCX within byte and page limits. PDF URI annotations are included as links when available. Scanned PDFs require OCR before intake.
2. **Privacy-first single-call extraction:** The [intake service](src/job_automation/candidate/service.py) extracts and scrubs contacts, recognized street, unit and postal details, and hard PII before model calls; date of birth and country-scoped work authorizations stay local via upfront facts. The model may infer a country from sanitized résumé text. Alphabetic URL slugs can be retained, while sensitive numeric identifiers in URLs are redacted. [The parser](src/job_automation/infrastructure/llm/resume_parser.py) runs `resume-extraction-v10` with one primary semantic call via `LLMPort` / LangChain [ChatOllama](src/job_automation/infrastructure/llm/ollama.py) and bounded technical retries.
3. **Deterministic validation, v1→v2→v3 upgrade, and SQLite CAS persistence:** [Validation and mapping](src/job_automation/candidate/extraction.py) recover misplaced prose into ordered `highlights`, verify link URLs against source text, derive position `is_current` and education completion status in Python, normalize position locations to structured or remote values, retain projects without dates, and link `CandidateSkill` mentions across positions, projects, education, and credentials. Original files remain in private local storage while [SQLite](src/job_automation/infrastructure/storage/candidate_repo.py) persists structured facts with optimistic revision checks (CAS), merges revisions via [stable identity rules](src/job_automation/candidate/merge.py), and deterministically [upgrades legacy v1 and v2 records on read](src/job_automation/candidate/migration.py).
4. **Masked CLI review and confirmation:** The [intake CLI](src/job_automation/intake_cli.py) exposes `upfront`, `ingest`, `review`, `gaps`, `confirm`, and `status`, masking `street`, `unit`, `postal_code`, email, phone, DOB, and work authorizations. The interactive `gaps` action supports human resolution without automatically confirming the candidate. Blocking gaps and ambiguities surface for human resolution, and a candidate reaches `ready` only after explicit confirmation of the saved revision.
5. **Skill catalog and deterministic qualification resolution:** [Stage 2 migration `0002`](src/job_automation/infrastructure/storage/migrations/0002_stage2_skill_catalog.sql) and the [SQLite skill repository](src/job_automation/infrastructure/storage/skill_repo.py) persist an industry-neutral [skill catalog](src/job_automation/skills/models.py) seeded with aliases (`ML` → `Machine Learning`, `Postgres` → `PostgreSQL`) and cycle-free directed relations (`equivalent_to`, `implies`, `related_to`). The [skill service](src/job_automation/skills/service.py) supports optional bounded `ChatOllama` relation proposal (`enrich-skills` via [the skill relation proposer](src/job_automation/infrastructure/llm/skill_relation_proposer.py)) outside the resolver, filtering unknown skills, self-loops, and cycles before persistence without mutating `Candidate`. The pure [qualification resolver](src/job_automation/skills/resolver.py) (`resolve-skill`, `catalog-list`) runs with zero DB/LLM/I/O calls, computes non-overlapping dated `Position` interval unions and treats undated projects as skill-presence evidence, counts `0` professional years from education/credentials, and never interrogates the user about missing skills.
6. **Separate `JobPreferences` aggregate (`Candidate` 1:N):** [Job domain models](src/job_automation/jobs/models.py) and [contracts](src/job_automation/jobs/contracts.py) define a separate `JobPreferences` aggregate with optimistic CAS revision checks, preference-update invalidation that revokes non-terminal run and result visibility while preserving permanent `APPLIED`/`SKIPPED` history, and an isolation boundary ensuring search-time `work_authorization_assumptions` and `goals` never reach providers, local LLM prompts, or legal application answers.
7. **Isolated JobSpy discovery & provider boundary:** [The JobSpy adapter](src/job_automation/infrastructure/jobspy_adapter.py) runs grouped `JobSpy` 1.5.0 lookups inside a cancellable child worker (`ChildProcessLookupRunner`) with lookup deadline/reaping, reports per-board coverage (`exhausted_supported_search`, `timeout`, `rate_limited`, `needs_human`, `unavailable`, `bad_response`, `coverage_unknown`) alongside run status (`complete`/`partial`/`failed`/`interrupted`), blocks raw and plain-text hard PII with zero description writes and zero model calls, fetches descriptions as HTML and turns list items and breaks into separate lines (hidden blocks stripped) within a 128 KiB UTF-8 storage cap, and canonicalizes strict board URLs.
8. **Bounded max-2-pass query expansion:** When `expand_titles=True`, [the job inference module](src/job_automation/infrastructure/llm/job_inference.py) runs `jobs-expand-titles-v1` via `LLMPort` / `ChatOllama` while deterministic guards in [job policies](src/job_automation/jobs/policies.py) restrict pass 1 to aliases/adjacent titles, pass 2 to related roles, forbid automatic geography expansion, and allow at most one adjacent seniority step.
9. **Pure normalization, `OD-25` deduplication & pre-LLM filtering:** [Job policies](src/job_automation/jobs/policies.py) normalize company, title, and comparable geography, resolve cross-provider pairs with Indeed canonical precedence, retained aliases, and preserved distinct Indeed IDs, enforce scope and keyword eligibility (with `hybrid` scopes admitting `hybrid` or `onsite` postings matching city, region, and country while `remote` stays strict and `work_mode=None` stays rejected), order preparation queues by stated minimum compensation within equal currency/period cohorts, and enforce permanent `APPLIED`/`SKIPPED` terminal exclusion strictly before any LLM extraction.
10. **Structured job requirements extraction:** `jobs-extract-requirements-v4` in [the job inference module](src/job_automation/infrastructure/llm/job_inference.py) wraps untrusted descriptions in escaped delimiters, emits metadata-only traces via [inference tracing](src/job_automation/shared/llm_trace.py), validates strict required-key wire DTOs separately from domain models, numbers the description lines so the model cites a line number per requirement and Python resolves it to the exact line text (no copied quotes), separating administrative conditions from professional `AND`/`OR` skill groups and experience requirements (distinguishing true zero statements from incomplete outputs), and never mutates `Candidate`. Descriptions over 1,500 characters are cut down in Python to at most 30 requirement sentences, grouped into labelled blocks (authorization, education, experience, skills, other) with catalog skill names counted as signals; text with no signal returns `none_stated` with zero calls. A rule-built draft goes into the prompt as an example the model may correct, so each job costs one call (two only when the output is invalid and repaired). When the model's answer is incomplete, the draft is saved as a `|partial` snapshot that is never reused or scored, and the run report counts it.
11. **SQLite `0003` checkpoints, cross-process locks & CLI:** [Stage 3 migration `0003`](src/job_automation/infrastructure/storage/migrations/0003_stage3_job_search.sql), [the SQLite job repository](src/job_automation/infrastructure/storage/job_repo.py), and [the job search service](src/job_automation/jobs/service.py) persist ordered queue chunks (`<=32` entries) and per-entry extraction commits in short transactions with immutable terminal triggers, support durable-text `resume-search` with zero provider lookups, serialize local search and model execution across module CLI processes via [private advisory locks](src/job_automation/infrastructure/local_lock.py) (`SerializedLLMPort` + `AsyncSearchLease`), and expose `preferences-create`, `preferences-replace`, `preferences-show`, `preferences-list`, `search`, `resume-search`, and `results` via [the job search CLI](src/job_automation/job_search_cli.py).
12. **Synthetic extraction comparison:** The [benchmark runner](src/job_automation/bench.py) (`python -m job_automation.bench 01-extract --alternate-model M`) compares two configurations on the same versioned synthetic résumé and posting cases. It presents anonymous outputs for rating before revealing the settings, factual scores, call counts and elapsed time, then saves local evidence outside Git. [Benchmark tests](tests/test_extraction_benchmark.py) exercise the flow offline with fixed responses; live model comparisons require an explicit operator invocation and local Ollama.

13. **Document tailoring and review:** For a posting that routes to `advance`, the [tailoring service](src/job_automation/tailoring/service.py) selects confirmed candidate evidence with [pure rules](src/job_automation/tailoring/documents.py) and makes one writer call for the résumé and cover letter together; Python renders employers, titles, dates, education and contact lines itself, so the model only writes the summary, bullets and letter. Close, dropped and parked postings make no call. Document review is on by default and persisted in a private [file store](src/job_automation/infrastructure/storage/document_repo.py): both documents are shown and the run waits for approval before the document references are handed to the form stage. A requested change sends only the flagged document and replaces only that document, up to three times. Deterministic flags (invented number or employer, page and letter length, banned phrases) are recorded but never trigger a call, repair or block. Run `job_search_cli document-review [--set on|off]`; the offline [03-tailor benchmark](src/job_automation/tailor_benchmark.py) runs with `python -m job_automation.bench 03-tailor`.

14. **Single run driver:** `python -m job_automation run [--title T] [--location L] [--max-postings N] [--ats greenhouse,lever,ashby]` loads `./.env` (every setting is listed in [.env.example](.env.example)), asks the work-authorization questions once per covered country with no saved facts, then searches and takes one posting at a time through matching, tailoring and the form to the final submission review. Postings with score 60 or more and unknown eligibility are parked and offered in issue resolution, required fields the resolver cannot answer, the page marks invalid or that lose their value skip the posting, and the report lists outcomes, skip reasons, each failed field's label with its reason (`details`, using the page's own validation text when it has one) and model calls per posting. The offline [07-run benchmark](benchmarks/07-run) runs with `python -m job_automation.bench 07-run`.

**Prototype limits:** The prototype supports one local candidate and runs through `python -m job_automation.intake_cli` and `python -m job_automation.job_search_cli`. The offline test suite uses typed fake ports, synthetic rows, and temporary SQLite databases (zero live JobSpy HTTP or Ollama calls), while live extraction, skill-relation proposal, and job search require local Ollama and network access to supported boards. Because JobSpy 1.5.0 exposes only `is_remote` (leaving `work_from_home_type` unpopulated), `JobSpyAdapter` projects `is_remote=False` as `"onsite"` (non-remote), so a `hybrid` scope admits both `hybrid` and `onsite` postings matching the selected city, region, and country (`remote` stays strict and `work_mode=None` stays rejected). Multi-word `title_level` inputs (such as `Lead Senior Engineer`) fall back to the first target level for that lookup. Still on the roadmap: FastAPI/SSE, an installed `job-agent` command and a desktop UI.

## Engineering Highlights

- **Strict hexagonal and domain boundaries:** The [candidate domain](src/job_automation/candidate/models.py), [skill domain](src/job_automation/skills/models.py), and [jobs domain](src/job_automation/jobs/models.py) are pure Pydantic models (`skills/models.py` has zero `candidate` imports; `skills/resolver.py` and [job policies](src/job_automation/jobs/policies.py) have zero DB, HTTP, JobSpy, pandas, LLM, or disk I/O imports; LangChain `ChatOllama` is isolated strictly to [the Ollama adapter](src/job_automation/infrastructure/llm/ollama.py)). The [composition root](src/job_automation/bootstrap.py) wires concrete adapters, and [import boundary tests](tests/test_import_boundaries.py) enforce dependency direction and forbid deferred/retired symbols.
- **Native SQLite WAL, FK, forward migrations, and terminal immutability:** [Intake storage tests](tests/test_intake_storage.py) and [job storage tests](tests/test_job_storage.py) verify forward migrations (`0001`, `0002`, and `0003`), file containment, restart recovery, deterministic `v1 -> v2 -> v3` upgrades, immutable terminal triggers on `jobs`, chunked queue checkpoints, and CAS revision checks that reject stale edits.
- **Shared cross-process advisory locks & offline strict verification:** [Local lock tests](tests/test_local_lock.py) verify shared app-data-root `llm/inference.lock` (`SerializedLLMPort`) and `jobs/search.lock` (`AsyncSearchLease`) across processes. [CI](.github/workflows/ci.yml) verifies `uv.lock` and runs `compileall`, offline `pytest`, `ruff`, and strict `mypy` with `pydantic.mypy` on Python 3.11 and 3.12. [Privacy tests](tests/test_dates_and_privacy.py), [JobSpy adapter tests](tests/test_jobspy_adapter.py), and [job policy tests](tests/test_job_policies.py) run strictly offline with synthetic fixtures.

## Try It / Verification

Use Python 3.11 or later. From the repository root, install the locked test environment:

```bash
uv sync --locked --extra test --extra browser
```

Run the offline checks. The tests need no running Ollama instance or network access:

```bash
uv run --no-sync python -m compileall -q src tests
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --no-sync python -m pytest -q --tb=short -p no:cacheprovider
uv run --no-sync ruff check src tests
uv run --no-sync mypy --config-file pyproject.toml --no-incremental src tests
uv run --no-sync python -m job_automation.intake_cli --help
uv run --no-sync python -m job_automation.job_search_cli --help
uv run --no-sync python -m job_automation run --help
```

The test run reports passing tests and exits `0`; the lint and type checks report no issues. To exercise the synthetic extraction benchmark tests independently, run `uv run --no-sync python -m pytest -q tests/test_extraction_benchmark.py`; the expected result is a passing test run without Ollama. `uv run --no-sync python -m job_automation.bench all` runs the synthetic tailoring benchmark with recorded responses and prints `PASS`.

## Future Additions

- **Compatibility ranking (Stage 5):** Administrative eligibility separation and weighted compatibility scoring over the prepared job list.
- **Factual tailoring (Stage 6):** Résumé and cover-letter tailoring grounded in confirmed candidate facts.
- **Application assistance (Stage 7):** Browser form automation with human verification and fail-closed submission controls.
- **Workflow, API, and desktop UI (Stage 8):** Workflow coordination, a local FastAPI/SSE backend, an installed `job-agent` command, and a React/TypeScript/Electron desktop shell.

## License

MIT License. See [LICENSE](LICENSE).

## Benchmark summary

`uv run --no-sync python -m job_automation.bench all` (offline, about 2 s) prints one held-out row per stage; stage 01 is the live blind comparison `bench 01-extract`. Baseline equals final: no prompt candidate or extra rule beat the current one offline, so nothing was adopted.

| stage | accuracy | calls/item | deterministic share | p50 ms |
|---|---|---|---|---|
| 02-match | 1 | 1 | 0.125 | ~11 |
| 03-tailor | 1 | 1 | 0.222 | ~2 |
| 04-forms | 1 | 0.111 | 0.889 | ~0.2 |
| 05-resolve | 1 | 0.333 | n/a | ~4 |
| 07-run | 1 | 2.778 per posting | 0.111 | ~75 |
