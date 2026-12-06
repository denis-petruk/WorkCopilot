# WorkCopilot (`job_automation`)

WorkCopilot is a local-first tool for individual job seekers who want to organize their career history and reuse verified facts in future applications. The current prototype covers **Stage 1 — Resume Intake & Candidate**.

## What Works Today

The intake workflow turns a résumé file into a local candidate record that you can review, edit, and confirm. The [synthetic workflow test](tests/test_intake_workflow.py) exercises the full path with a fake model and a temporary database:

1. The [document decoder](src/job_automation/infrastructure/documents/decoder.py) reads TXT, Markdown, PDF, or DOCX within size and page limits. Scanned PDFs need OCR before intake.
2. The [intake service](src/job_automation/candidate/service.py) separates private contact details and sensitive fields from the text sent to the model. Date of birth is supplied separately and stays local. [The parser](src/job_automation/infrastructure/llm/resume_parser.py) uses `resume-extraction-v7` and makes one primary semantic extraction call, with a bounded technical retry for eligible failures.
3. The [domain mapper](src/job_automation/candidate/extraction.py) validates extracted facts as a structured candidate. The original file stays in private local storage and the structured candidate is saved in [SQLite](src/job_automation/infrastructure/storage/candidate_repo.py). A revised résumé merges into the same candidate while preserving stable identities and confirmed edits.
4. The [intake CLI](src/job_automation/intake_cli.py) exposes review and confirmation. Missing or ambiguous facts surface for human review, and a candidate becomes ready after explicit confirmation of the saved revision.

The prototype supports one local candidate. The intake CLI runs as a Python module. Live extraction uses local Ollama, while the offline suite uses a fake model. Job search, document tailoring, browser automation, and the desktop UI remain on the roadmap.

## Engineering Highlights

- **Typed boundaries:** Extraction data is validated separately from [candidate domain rules](src/job_automation/candidate/models.py). The [composition root](src/job_automation/bootstrap.py) connects the service to concrete adapters, and [import tests](tests/test_import_boundaries.py) enforce the dependency direction.
- **Local persistence:** [Storage tests](tests/test_intake_storage.py) exercise migrations, file containment, recovery, and revision checks that reject stale edits. SQLite uses WAL and foreign keys.
- **Offline verification:** [CI](.github/workflows/ci.yml) checks the dependency lock and runs tests, Ruff, and strict mypy with the Pydantic plugin on Python 3.11 and 3.12. The [privacy tests](tests/test_dates_and_privacy.py) use synthetic inputs.

## Try It / Verification

Use Python 3.11 or later. From the repository root, install the locked test environment:

```bash
uv sync --locked --extra test
```

Run the offline checks. The tests need no running Ollama instance and are expected to report `87 passed`.

```bash
uv run --no-sync python -m compileall -q src tests
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --no-sync python -m pytest -q --tb=short -p no:cacheprovider
uv run --no-sync ruff check src tests
uv run --no-sync mypy --config-file pyproject.toml --no-incremental src tests
uv run --no-sync python -m job_automation.intake_cli --help
```

## Future Additions

- **Skill catalog and qualification resolution:** Canonical skills, aliases, and relationships.
- **Job discovery and matching:** Search preferences, posting extraction, deduplication, and compatibility scoring.
- **Factual tailoring:** Résumé and cover-letter tailoring grounded in confirmed candidate facts.
- **Application assistance:** Browser form automation with human verification and submission controls.
- **Workflow, API, and desktop UI:** Workflow coordination, a local FastAPI backend, an installed `job-agent` command, and a React/TypeScript desktop shell.

## License

MIT License. See [LICENSE](LICENSE).
