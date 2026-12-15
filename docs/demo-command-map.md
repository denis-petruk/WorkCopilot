# Command Map & Safe Verification Guide

The owner runs the workflow through the module CLIs below and the offline benchmarks (`python -m job_automation bench`). The owner runs private inputs locally.

> **Scope / Area:** Exact working directories, prerequisites, offline developer/verification commands, unavailable runtime routes, and workflow CLI commands
> **Product Stage:** Stages 1–36b (terminal pipeline, LangGraph run/form orchestration, benchmarks & offline verification; Run-3 recovery tracked in [project-status.md](./project-status.md))
> **Claim Status:** `implemented/exists` (Stages 1–36b offline checks `compileall`, `pytest`, `ruff`, `mypy`, `uv lock --check`, `bench all`, and `python -m job_automation --help`); `future surfaces` (FastAPI, `frontend/`, `job-agent` — currently **unavailable/absent**)
> **Owner:** `app maintainer`
> **Applicable Decision & Acceptance IDs:** `D21`, `D22`, `D23`, `EF-AC06`, `EF-AC10`, `EF-AC11`, `EF-AC12`, `AC48`, `EX-07`
> **Current Links:** [project-status.md](./project-status.md) · [testing-benchmarks.md](./testing-benchmarks.md) · [source-notes.md](./source-notes.md)

---

## 1. Critical Collection Rule (`pytest exit 5`)

> **Mandatory Gate Rule:** `pytest` exiting with code **`5`** (`no tests collected / no tests ran`) ALWAYS means **empty collection → `BLOCKED` / `FAIL`**, NEVER a demo or verification pass — even if `compileall` and `ruff` exit `0`.

---

## 2. Active Offline Verification Commands (`cwd`: the `job_automation` repository root)

Prerequisites: `uv 0.12.13+`, `.venv` synced via `uv sync --locked --extra test` (Python `3.11`/`3.12`/`3.13`), zero network calls, zero Ollama calls, zero private `.env`/`data/`/`resumes/`/`*.pdf` reads.

| Check | Exact Command (`cwd`: repository root) | Fixture / Input | Expected Exit & Effect | Status |
|---|---|---|---|---|
| Lock integrity | `uv lock --check` | `pyproject.toml` + `uv.lock` | Exit `0` (lock file consistent; see latest gate run) | `implemented/exists` |
| `G1` Compile | `PYTHONPYCACHEPREFIX=/tmp/job-ef-pycache .venv/bin/python -m compileall -q src tests` | Safe `src/` & `tests/` | Exit `0` (syntax valid; does not prove imports or runtime) | `implemented/exists` |
| `G2` Collection | `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest --collect-only -q -p no:cacheprovider` | All `tests/test_*.py` modules | Exit `0`, nonempty collection (see latest gate run for the count) (`exit 5` = `BLOCKED`) | `implemented/exists` |
| `G2` Offline Suite | `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q --tb=short -p no:cacheprovider` | Local synthetic fixtures + typed fake ports + temp SQLite | Exit `0`, all collected tests pass (see latest gate run) (`0` Ollama/JobSpy/network calls) | `implemented/exists` |
| `G3a` Ruff Lint | `RUFF_NO_CACHE=true .venv/bin/ruff check src tests` | `src/` & `tests/` (`line-length=120`, `E/F/I/UP/B`) | Exit `0` (`All checks passed!`) | `implemented/exists` |
| `G3b` Strict `mypy` | `.venv/bin/python -m mypy --config-file pyproject.toml --no-incremental src tests` | `src/` & `tests/` with `pydantic.mypy` (see latest gate run for file count) | Exit `0`, `0` issues | `implemented/exists` |
| Intake CLI Help Smoke | `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m job_automation --help` | Module CLI (`load`, `upfront`, `ingest`, `review`, `confirm`, `status`, `profile`, `gaps`, `resolve-skill`, `catalog-list`, `enrich-skills`, `reset`) | Exit `0` (help rendered offline) | `implemented/exists` |
| Job Search & Run CLI Smoke | `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m job_automation run --help` | Module CLI (`preferences-*`, `search`, `resume-search`, `results`, `extract`, `tailor`, `run` with `--title`, `--location`, `--no-form`, `--form-site`, `--no-submit`, `--resume [RUN_ID]`, `document-review`, `final-review`, `traces`, `bench`) | Exit `0` (help rendered offline) | `implemented/exists` |

---

## 3. Unavailable / Parked Application Routes (`Absent in Active Tree`)

_Superseded; the original is not retained in this repository._

## 4. Engineering Gate Commands

The gate rules G1–G5 and their commands are described in [testing-benchmarks.md](./testing-benchmarks.md).
