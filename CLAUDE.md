# WorkCopilot

A local Python app (`job_automation`) that searches Greenhouse boards, tailors a résumé and letter, and fills the application form in Chrome. It handles real personal data, so the boundaries below matter more than speed. This repo is public.

Read [docs/architecture.md](docs/architecture.md), [docs/decisions.md](docs/decisions.md), [docs/runbook.md](docs/runbook.md), [docs/security.md](docs/security.md) and [docs/known-issues.md](docs/known-issues.md) as the task needs them. How quality is measured: [docs/evaluation.md](docs/evaluation.md). What is left: [docs/roadmap.md](docs/roadmap.md).

## Setup and checks

```bash
uv sync --locked --extra test --extra browser   # CI uses Python 3.13
.venv/bin/ruff check src tests evals
.venv/bin/python -m mypy --config-file pyproject.toml src tests evals
.venv/bin/python -m pytest -q --tb=short        # about 100 seconds
.venv/bin/python -m evals run                   # offline privacy and form-safety evals
python3 .claude/hooks/test_guard.py             # also runs in CI
python3 .claude/hooks/guard.py --check          # what CI runs on tracked files
```

- Google Chrome is needed for the real-browser form tests; without it they skip, so a green run may not have exercised them.
- When run as root, `test_write_safety_mode_symlink_and_unwritable` in `tests/entrypoints/test_run_diary.py` fails because root ignores folder permissions. That one failure is expected.

## Scope of v1

- NVIDIA Build is the only model provider and Greenhouse the only job site.
- One way in: the local page (`python -m job_automation`). `reset` is the only other command.
- The user gives an NVIDIA key once, a résumé, and two answers (allowed to work there, needs sponsorship). The name is asked only when code is not certain of it.
- A run asks nothing and stops twice per job: approve the documents, press Submit. Only the owner clicks Submit; do not add or describe an automatic one.
- No fallbacks: a step that fails skips that job with a plain reason.
- `src/` stays under 15,600 lines of Python. Remove something before adding.

## Safety boundaries

Changing any of these needs the owner's approval first. Details are in [docs/security.md](docs/security.md).

- No model gets a submit tool, so a prompt injection cannot send an application.
- Legal answers and hard PII are never answered by a model; they come from the confirmed profile or the user, because a guess there is a false statement in someone's name.
- Keep contact details and hard identifiers out of model requests. Treat this as a rule to uphold and verify in the code path you touch, not as something already proven everywhere.
- Never bypass or solve a CAPTCHA. One on the form is left to the user at the Submit stop; one that hides the form skips the job.
- No LinkedIn, as a source or destination.
- No live model, site or mail calls in tests, so tests stay repeatable and send nothing.
- Synthetic data only in tests, fixtures, docs and commits, because the repo is public.

## Conventions

- Layering is enforced by `tests/architecture/`. Wire concrete adapters only in `entrypoints/bootstrap.py`.
- `langgraph` is imported only in `run_graph.py` (assembly and driver) and, for `interrupt` alone, in the two nodes that stop: `document_nodes.py` and `form_nodes.py`. Browser automation is Patchright, never Playwright.
- mypy is strict and `type: ignore` needs an error code; add the reason beside it.
- Quality claims about model behavior come from live runs, not replayed answers, which have scored perfectly while the live model failed. Use the `live-eval` skill.
- Commits and PRs carry the owner's name only: no AI co-author or tool attribution lines.
- When behavior changes, update the doc that describes it in the same change.

## Traps

- A form run sends typed values and uploads files to the site before anyone clicks Submit, so never point an experiment at a real board's form.
- Every résumé upload and search round appends to `<app data root>/run-diary/YYYY-MM.md`, which is private and never committed. Set `JOB_AGENT_RUN_DIARY_DIR` for experiments.
- A run without `JOB_AGENT_APP_DATA_ROOT` uses the user's real profile and history.
- Cached results hide prompt, renderer and matcher changes unless you bump the matching version constant (search for `_VERSION` in `src/`).

## Done means

- The behavior is covered by a test that failed before the change.
- Ruff, mypy and pytest pass (apart from the root-only failure above). Do not add skip or xfail markers to get there; CI rejects them.
- A change that only a live run can confirm is reported as "live check pending", not as verified.
- The report to the owner says what was checked, what was not, and what is still risky.
