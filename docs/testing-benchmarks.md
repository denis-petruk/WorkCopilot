# Testing and live evaluation

Use fast tests to catch regressions in code. Use separate evidence to decide whether an authorized inference endpoint or real form works. A passing test run does not prove that a long résumé fits the model budget or that the browser reached an application form.

## Offline checks

Run from the repository root after [setup](../README.md#quick-start):

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/ruff check src tests
.venv/bin/python -m mypy --config-file pyproject.toml --no-incremental src tests
.venv/bin/python -m pytest -q --tb=short -p no:cacheprovider
```

Use the counts from the current run, including skips. An empty collection is not a pass. The default pytest selection excludes browser-marked tests. Check why a test was skipped before claiming its behavior was exercised.

| Contract | Where to start |
| --- | --- |
| Candidate privacy and truthful intake | [Dates and privacy](../tests/unit/candidate/test_dates_and_privacy.py), [PDF parsing](../tests/unit/candidate/test_intake_truthfulness_and_pdf_parsing.py) |
| Sensitive fields, legal answers and submission decisions | [Form checks](../tests/unit/forms/), [CLI flags](../tests/entrypoints/test_run_form_site_flags.py) |
| SQLite outcomes, revisions and locks | [Storage](../tests/infrastructure/storage/), [locking](../tests/infrastructure/locking/) |
| Eligibility, matching and site filters | [Job checks](../tests/unit/jobs/) |
| Document grounding and actual PDF output | [Document gate](../tests/unit/tailoring/), [PDF checks](../tests/infrastructure/documents/) |
| Dependency direction | [Architecture checks](../tests/architecture/) |

For a bug, keep the smallest sanitized input that reproduces it and assert an observable result. Prefer counts, output text, reason codes or a blocked action to assertions about private helper calls. Never replace a safety check with a model-quality score.

## Planned evaluations

These are acceptance criteria, not additional CLI commands or completed runs. Record the revision, model and settings, input identifiers, elapsed time, calls including retries, expected result, actual result and failure reason. Keep personal data, raw traces, private files and signed links out of the repository.

| Check | Input | What to inspect |
| --- | --- | --- |
| Intake | A verified NVIDIA deployment and synthetic 3–4 page PDF with a known answer key. The catalog command uses its fixed fixture only. | Record time and calls including retries; no cap errors, missing roles, or invented facts. Verify dates and status caveats as well as counts. |
| Match | 10–15 public Greenhouse descriptions with reviewed outcomes | Compare eligibility, match reasons and ranking. Distinguish missing data from a negative answer. |
| Tailor | A checked profile, matched postings and the actual rendered PDFs | Read the files and extract their text. Check grounding, dates, page count, clipping, readability and unsupported claims. |
| Forms | A browser and 3–5 sanitized local Greenhouse page captures | Check option selection, cookie prompts, synthetic file inputs, safe stops and absence of sensitive log values. Disable external requests. This checks captured layouts, not a live site. |

Follow the [release criteria](project-status.md) separately. A local replay or fixed NVIDIA catalog check cannot substitute for an authorized end-to-end run. On a live portal, `--no-submit` does not prevent intermediate uploads or autosave. If that interaction is not authorized, stop at `--no-form` and report the remaining gap.
