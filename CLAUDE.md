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
- Ollama, Groq, mail and sign-in code is frozen: leave it working, do not extend it, because effort there does not move v1.
- `auto` and the web page run until nothing is left. Only the owner clicks Submit; do not add or describe an automatic one.

## Safety boundaries

Changing any of these needs the owner's approval first. Details are in [docs/security.md](docs/security.md).

- No model gets a submit tool, so a prompt injection cannot send an application.
- Legal answers and hard PII are never answered by a model; they come from the confirmed profile or the user, because a guess there is a false statement in someone's name.
- Keep contact details and hard identifiers out of model requests. Treat this as a rule to uphold and verify in the code path you touch, not as something already proven everywhere.
- A CAPTCHA pauses the run for the user. Never bypass or solve it.
- No LinkedIn, as a source or destination.
- No live model, site or mail calls in tests, so tests stay repeatable and send nothing.
- Synthetic data only in tests, fixtures, docs and commits, because the repo is public.

## Conventions

- Layering is enforced by `tests/architecture/`. Wire concrete adapters only in `entrypoints/bootstrap.py`.
- `langgraph` is imported only in `run_graph.py` (assembly and driver), the node files that call `interrupt` (`document_nodes.py`, `form_nodes.py`, `resolve_nodes.py`, and only `interrupt` there), `form_graph.py` and `entrypoints/bootstrap.py`. Browser automation is Patchright, never Playwright.
- mypy is strict and `type: ignore` needs an error code; add the reason beside it.
- Quality claims about model behavior come from live runs, not replayed answers, which have scored perfectly while the live model failed. Use the `live-eval` skill.
- Commits and PRs carry the owner's name only: no AI co-author or tool attribution lines.
- When behavior changes, update the doc that describes it in the same change.

## Traps

- `--no-submit` still sends typed values and uploads files to the site. Use `--no-form` when nothing may reach it.
- Every `load` or `run` appends to the tracked `docs/run-diary/YYYY-MM.md`. Set `JOB_AGENT_RUN_DIARY_DIR` for experiments, and read the diff before committing diary entries.
- A run without `JOB_AGENT_APP_DATA_ROOT` uses the user's real profile and history.
- Cached results hide prompt, renderer and matcher changes unless you bump the matching version constant (search for `_VERSION` in `src/`).

## Done means

- The behavior is covered by a test that failed before the change.
- Ruff, mypy and pytest pass (apart from the root-only failure above). Do not add skip or xfail markers to get there; CI rejects them.
- A change that only a live run can confirm is reported as "live check pending", not as verified.
- The report to the owner says what was checked, what was not, and what is still risky.
