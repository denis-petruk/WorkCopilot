# Project status

**v1.0 is not yet verified end to end on live postings.** The target is one `start` invocation with a résumé: automatic Greenhouse discovery, matching, tailored PDFs, and a filled form with no final submission. This page tracks release scope. See [known issues](known-issues.md) for failure details and the [development diary](history.md) for the experiments behind these decisions.

**Inference architecture (3 working providers):** WorkCopilot supports **Ollama** (default, local), **NVIDIA Build**, and **Groq** behind the shared `LLMPort` / `LLMToolPort` boundary, selectable via `LLM_PROVIDER=ollama|nvidia|groq` or `--provider ollama|nvidia|groq` on `app`, `load`, `start`, and `run`. All storage, matching, PDF rendering, and form controls remain local.

| Provider | Transport & Default Model | Configuration |
| --- | --- | --- |
| **Ollama** (default) | Local `ChatOllama` (`http://127.0.0.1:11434`), `qwen3.5:9b` | `LLM_PROVIDER=ollama`, `MODEL_EXTRACT` / `MODEL_WRITER` / `MODEL_FORM` |
| **NVIDIA Build** | chat-completions HTTPS via `httpx` (`https://integrate.api.nvidia.com/v1`), `nvidia/nemotron-3.5-lightning-30b-a3b` | `LLM_PROVIDER=nvidia`, `NVIDIA_API_KEY`, optional `NVIDIA_MODEL` |
| **Groq** | chat-completions HTTPS via `httpx` (`https://api.groq.com/openai/v1`), `llama-3.3-70b-versatile` | `LLM_PROVIDER=groq`, `GROQ_API_KEY`, optional `GROQ_MODEL` |

## What works and what is still unproven

| Stage | Available evidence | Missing evidence |
| --- | --- | --- |
| Intake (3 providers) | Offline contract suite (`465` passing tests, Ruff, strict mypy) verifies `OllamaLLMAdapter`, `NvidiaLLMAdapter`, and `GroqLLMAdapter` structured output, `json_object` fallback, tool calling, error mapping, and provider-scoped cache isolation. | Live résumé extraction pass rate and latency on target multi-page PDFs for each provider (`ollama`, `nvidia`, `groq`). |
| Discovery and matching | `--greenhouse-board TOKEN` selects the direct JSON provider. Offline tests verify multi-board pagination, deduplication, and W3 ranking. | Verify the direct route against live public Greenhouse listings. |
| Tailoring | The document gate checks claims against candidate facts. ReportLab renders 1-page PDFs deterministically. | Inspect rendered résumés and cover letters (text extraction, date precision, page fit) on live target postings. |
| Forms | The terminal pauses for CAPTCHA/human verification and stops before submission by default (`--no-submit`). | Confirm live Greenhouse form fields fill accurately and reach the manual stop cleanly. |

**First-use note:** If work authorization or sponsorship is unconfirmed after intake, `start` produces provisional drafts only (`--no-form`) until the user confirms those facts in **2. View / edit profile**. Work authorization is never inferred automatically.

**Discovery boundary:** The primary automatic route is the public Greenhouse jobs API for selected employer boards (`--greenhouse-board`). Indeed remains available as a legacy JobSpy route; LinkedIn is excluded as a search source and application target.

## Now: v1.0

1. **Verify live intake across all 3 providers.** Run `load /path/to/resume.pdf --provider <ollama|nvidia|groq>` and verify roles, dates, projects, and skills against the source PDF.
2. **Verify direct Greenhouse discovery.** Fetch public board listings, retain usable application links, and check deduplication and matching against the original job descriptions.
3. **Check the entire path.** Use the [evaluation plan](testing-benchmarks.md) and [runbook](runbook.md). Verify the content of the files and form fields, not just the process exit code.

**Release criterion:** Complete 3–5 consecutive eligible Greenhouse postings, from a single résumé invocation per case through readable, grounded PDFs to the manual stop before submission. Count distinct jobs across separate direct board runs, since each prepares at most one. Record failures as well as successes. Require zero final submissions and no sensitive data in traces. Use an authorized test environment for interaction; saved forms alone do not establish live compatibility. Never send test applications to employers.

## Next: v1.1

- Extend direct board discovery to Lever and Ashby after the first provider works reliably.
- Check recovery after a browser interruption and add explicit handling for mandatory video, payment and identity checks.
- Refine page density and cover-letter openings. Track remaining maintenance in [known issues](known-issues.md).

## Future: v2 research

### OS-level GUI automation as an alternative browser driver

Explore an accessibility-based driver behind the browser interface for **authorized** workflows where controls do not expose usable page structure. Evaluate local text recognition, focus isolation and the risk of sending input to the wrong window. This is a design option, not a shipped feature. A denied session remains a stop condition; keep human verification and submission controls in place regardless of driver.
