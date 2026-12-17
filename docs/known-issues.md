# Known Issues

The [roadmap](project-status.md) sets release scope. This page records the evidence needed to close each issue. A code change or an offline test alone does not close a live defect.

## v1.0 blockers

| Priority | Issue | Evidence needed |
| --- | --- | --- |
| **P0** | Real-data inference is not yet approved or verified. | Verify the NVIDIA deployment, data-use terms and guard before using candidate data. The catalog check has no résumé input. |
| **P0** | Long résumé extraction; historical Ollama comparison: The `resume-extraction-v12` control on `qwen3.5:9b` hit the 8,192-token cap on every first attempt in the recorded trial. The four-call F2 prototype avoided the cap but returned six roles and four projects instead of three of each. | One synthetic v13 import passed the three-role and three-project check. Repeat across long layouts, checking dates, planned skills and status caveats as well as counts. Record calls including retries, cap hits and wall time. See [experiment history](history.md). |
| **P1** | Direct Greenhouse discovery. Filtering results by destination does not guarantee access to the source board. | Verify direct retrieval, usable application links, deduplication and meaningful results for the title and location. Distinguish an empty board from a retrieval error. |
| **P1** | Full no-submit path. A run can finish without ever reaching a form. | Check actual documents and per-posting outcomes against the [release criteria](project-status.md), including privacy of traces and no final submission. |

### Checks to carry forward

- **Intake:** Ensure wrapped skill categories and bullets remain intact, study plans are not turned into experience, and the imported profile retains credentials, issuers, locations, leadership roles and project caveats.
- **Search:** Check paging stop reasons and reconcile duplicate occurrences against unique jobs.
- **Tailoring:** Preserve year-only dates, cite the right employer and project, avoid unconfirmed commute claims, and inspect page breaks, contact separators and certification layout. Compare the final PDF to the approved text.
- **Forms:** Verify cookie prompts, stalled pages and parked reasons. An unrelated Save action is not progress. Keep sensitive values out of traces and do not count a parked posting twice.

## v1.1 follow-up

- **P2:** Test browser interruption and recovery without duplicate registration, uploads or submission attempts.
- **P2:** Improve one-page fill density, cover-letter introductions and consistency between the letter and résumé.

### Minor Code Cleanups
- **`TracePublisher._emit` (`shared/llm_trace.py`)** catches `BaseException`/`Exception` too broadly in a way that can swallow `asyncio.CancelledError`, and best-effort trace handlers drop events without incrementing a dropped-event counter.
- **`SubmissionGate`:** Check whether a lower-level per-posting grant can survive a change in review settings. Terminal runs now stop before submission regardless of that setting.
- **`_HARD` regex (`forms/domain/fill.py`)**: Contains duplicate/redundant alternatives that can be simplified.
- **Duplicate run-setup binding (`entrypoints/_job_search.py` & `app.py`)**: Interactive runs bind `ports.form` before wrapping interrupts, leaving an unused initial binding.
- **Narrowing type ignores (`orchestration/run_graph.py`)**: Several `# type: ignore` comments lack explicit reason codes and can be replaced with narrower types.
- **`app_state.json` writes**: Currently overwrite in place (`O_TRUNC`) instead of atomic temp-file + `os.replace` (affecting only remembered last search title/location on an interrupted write).

### Deferred Feature: Automated Blocker Policy
Automated detection and handling of postings requiring **mandatory video interviews** (`SKIP_JOB`), **payment** (`SKIP_JOB`), or **identity verification** (`ASK_USER` / park) is planned for a future release. Until implemented, handle those cases manually using [runbook.md](./runbook.md).
