# Testing and five gates

Canonical policy: `docs/project/testing-benchmark.md`. Four levels: pure-domain unit tests; repository/adapter integration with temporary SQLite or fakes; workflow tests for native LangGraph, concurrency and cancellation; architecture AST/import-boundary tests. Offline and synthetic only — never live Ollama, mail, employer sites, Keychain values or personal résumés. The isolated browser-contract lane may use synthetic local pages when explicitly marked and is excluded from the default suite. Reproduce a regression with a failing test before fixing it.

## Five mandatory gates (repository root)
```sh
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
# Gate 4: independent arch-reviewer verdict
# Gate 5: independent security-reviewer verdict + git status --short + staged-path audit
```
Frontend changes additionally, from `frontend/`: `npm run typecheck`, `npm run lint`, `npm test`, `npm run build`.

Use the repository interpreter (`.venv`) when present; resolve the real environment instead of faking it. Run every gate even after an earlier failure when safe; report each exit code and verdict. `PASS` / `FAIL` / `BLOCKED` — never accept a phase while blocked. Gate 4/5 must be independent; if a role cannot be spawned, disclose inline review and lack of independence rather than representing it as delegated. Do not weaken, skip or filter tests to get green, and keep pre-existing baseline failures visible.

CI currently targets Python 3.11/3.12 and runs Ruff plus pytest; it does not run compileall, the frontend suite or reviewer gates. Verify dependency compatibility before changing CI. Benchmark dataset and runs are deferred (`D01`); do not claim a performance improvement without measurement.
