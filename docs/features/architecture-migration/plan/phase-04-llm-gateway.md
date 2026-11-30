# Phase 4 — Settings and shared LLM gateway

**Status:** APPROVED at Gate 2 (2026-11-29); ready to execute after phases 1–2 PASS. **Depends on:** phases 1–2 PASS. **Owner:** phase coder; independent architecture/security reviewers.
**Approved design:** §5.7, §5.8, §13 phase 4.
**Plan decisions:** PD-04 (`pydantic-settings`), PD-09 (compatibility fields).

## Goal and approved decisions

Centralize configuration in one validated `AppSettings` and add the single-worker, priority LLM gateway with an Ollama adapter and a fake-testable port. No legacy call path changes; the legacy `OllamaLLMClient` remains the production adapter until phase 9.

## Exact paths

Create:

- `src/job_automation/config.py`
- `src/job_automation/shared/llm.py`
- `src/job_automation/infrastructure/llm/__init__.py`
- `src/job_automation/infrastructure/llm/ollama.py`
- `src/job_automation/infrastructure/llm/gateway.py`
- `tests/test_target_settings.py`
- `tests/test_target_llm_gateway.py`
- `tests/test_target_ollama_adapter.py`

Modify:

- `pyproject.toml` (add `pydantic-settings>=2.6,<3` to runtime dependencies only)
- `docs/features/architecture-migration/acceptance-receipt.md`
- `docs/features/architecture-migration/receipts/phase-04.md`

Delete: none.

## Contracts

- `AppSettings(BaseSettings)` with `env_prefix="JOB_AGENT_"`, `extra="forbid"` and the §5.8 fields. Compatibility fields required because the existing process already reads them: `web_port: int = 8765`, `test_lane: bool = False`. Documented unprefixed names stay supported through `AliasChoices`: `OLLAMA_HOST`, `OLLAMA_TIMEOUT`, `OLLAMA_NUM_CTX`, `OLLAMA_NUM_PREDICT`, `OLLAMA_TEMPERATURE`, `WRITER_TEMPERATURE`, `MODEL_EXTRACT`, `MODEL_WRITER`, `MODEL_FORM`, `GMAIL_OAUTH_PATH`, `GMAIL_CREDENTIALS_PATH`, `GMAIL_MCP_COMMAND`, `ICLOUD_MCP_COMMAND`, `ICLOUD_USERNAME`, `ICLOUD_KEYRING_SERVICE`. No secret has a default. Invalid values raise a typed configuration error at startup.
- `shared/llm.py`: `LLMPriority`, `LLMRequest`, `LLMResult`, `LLMPort` exactly as §5.7 (PD-11). No implementation imports.
- `gateway.py`: `LLMGateway(LLMPort)` implements the shared contracts. One worker task, one active inference, priority queue ordered `(priority, sequence, request)`, bounded queue, timeout, cancellation, typed `LLMQueueFull`/`LLMTimeout`/`LLMSchemaError`/`LLMCancelled`. At most one schema-validation retry; none for unsupported capability or oversized context. No preemption.
- `ollama.py`: `OllamaLLMAdapter(settings, role)` uses ChatOllama structured output; model name from settings, never from a hidden env read; no Candidate/Job/batch logic; no secret access.
- Gateway must not import `candidate`, `jobs`, `tailoring`, `applications` or any repository; it accepts a prompt, schema name and schema type only.

## Tests and acceptance

`tests/test_target_settings.py`:

- `test_settings_centralize_worker_model_threshold_timeout_paths_and_mcp_limits` — AC47.
- `test_invalid_settings_fail_startup_with_typed_error` — AC47.
- `test_documented_env_names_remain_supported_as_aliases` — AC47/AC03.
- `test_web_port_and_test_lane_do_not_trip_extra_forbid` — PD-09 regression.
- `test_no_secret_has_a_default` — AC47/AC46.

`tests/test_target_llm_gateway.py`:

- `test_one_active_inference_at_a_time` — AC22/AC30.
- `test_priority_order_application_tailoring_analyzer` — AC30.
- `test_timeout_cancellation_and_queue_overflow_are_typed` — AC30.
- `test_one_schema_retry_then_typed_failure` — AC30.
- `test_fake_adapter_substitution_proves_no_provider_coupling` — AC31.
- `test_gateway_has_no_business_rules_and_does_not_assemble_batches` — AC31 (AST/import assertions).

`tests/test_target_ollama_adapter.py`:

- `test_local_model_default_and_role_mapping` — AC03/AC30.
- `test_adapter_reads_no_environment_and_no_secret` — AC47/AC46.
- `test_invalid_structured_output_becomes_typed_schema_error` — AC30 (fake transport only, no live Ollama).

No test starts Ollama, downloads a model or contacts a network endpoint.

## Rollback

Remove `config.py`, `infrastructure/llm/` and the three tests; remove the `pydantic-settings` dependency line. The legacy adapter and all legacy env reads remain untouched, so behavior reverts exactly.

## Quality gates

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
```

No frontend. Gates 4–5 verify: one worker and one active call, no priority inversion, no business rules in the gateway, no secret/default leak, no live network in tests.

## Decision and acceptance coverage

| Decision | Acceptance | Exact planned evidence |
|---|---|---|
| A03 | AC03 | `test_target_ollama_adapter.py::test_local_model_default_and_role_mapping`; `test_target_settings.py::test_documented_env_names_remain_supported_as_aliases` |
| A11 | AC22 | `test_target_llm_gateway.py::test_one_active_inference_at_a_time` |
| A13 | AC30, AC31 | `test_target_llm_gateway.py` five gateway tests; `test_target_ollama_adapter.py` |
| A21 | AC46 | `test_target_settings.py::test_no_secret_has_a_default`; adapter no-secret test |
| A22 | AC47 | `test_target_settings.py` five tests |
| A23 | AC48 | compile/pytest/Ruff + two independent reviews |
