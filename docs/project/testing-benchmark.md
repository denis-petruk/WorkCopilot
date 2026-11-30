# Verification and benchmark policy

## Automated tests
Four levels: unit pure domain, integration repositories/adapters with temp SQLite/fakes, workflow tests for native LangGraph and concurrency, architecture AST/import-boundary tests. Offline synthetic only; no live Ollama, mail, real browser navigation, employer sites, Keychain values or personal resume. Existing isolated browser-contract lane may use synthetic local test pages when explicitly marked; excluded from default suite. Preserve current offline fast baseline as a target, measure real duration; do not claim fixed <2s until measured. Regression test fails before fix and passes after. Include migrations, concurrency/cancellation/interrupt liveness, permanent exclusion, uncertain submission, factual validation, token-free deterministic resolution, API/SSE, redaction, PDF one page and text roundtrip.

## Five mandatory gates
1. Compile/build: `.venv/bin/python -m compileall -q src tests` (also import/entry-point coverage via tests; compileall alone does not prove imports).
2. Functional: `.venv/bin/python -m pytest -q --tb=short`.
3. Lint: `.venv/bin/ruff check src tests`.
4. `arch-reviewer`: scope, approved design, dependency boundaries, state/queue/port/transaction invariants; independent read-only verdict.
5. `security-reviewer`: privacy, permissions, secrets, external side effects, injection, sensitive fields, permanent submission safety; `git status --short` and staged path audit.

For frontend changes additionally run from `frontend/`: `npm run typecheck`, `npm run lint`, `npm test`, `npm run build`. Use repo interpreter if `.venv` missing; resolve actual environment, do not fake. CI current Python 3.11/3.12 baseline from archive; verify dependency compatibility first. Run every gate even if earlier failure when safe; report independent status and exit code. `PASS/FAIL/BLOCKED`; no phase acceptance when blocked. Gate 4/5 independent reviewers if available; if inline, disclose lack of independence and do not represent as delegated. Don't weaken tests or filters to get green. CI should mirror deterministic checks including frontend and no real services; review separate from CI.

## Benchmark (deferred dataset)
`benchmark.py` separate developer entry, no real submissions. Modes quality (factual accuracy, evidence, relevance, one-page ATS readability and quality scores), performance (RAM/peak RSS, latency, throughput, token metrics, request count, 1/2/3 workers, model context pressure; GPU metrics only if supported), model comparison (same input/prompt/model version, report repeatability). Use actual local inference only in explicit benchmark run. Initial target 2 workers, one active model call; compare later. Plan dataset one synthetic Candidate, 10 varied jobs, expected eligibility/matching, synthetic forms and known evidence. User deferred dataset creation; scaffold/contract only if not distracting from migration. No production monitoring platform; lightweight redacted native logging and run IDs. Benchmark output outside repo or sanitized summaries only. No claimed performance improvements until measured.
