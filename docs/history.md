# Development diary

**The hardest bug so far turned three roles into six.** The output was valid, arrived faster, and fit the model’s token budget. It was also wrong. That failure changed what counts as evidence for this project.

Read the entries below for the decisions behind the code. [Project status](project-status.md) tracks what is ready today; the [changelog](../CHANGELOG.md) lists individual changes.

## December 17, 2026 · Unified 3-provider inference (Ollama, NVIDIA Build, Groq)

Wired all three working inference providers behind `LLMPort` / `LLMToolPort` with zero extra SDK dependencies: local **Ollama** remains the default, while **NVIDIA Build** and **Groq** run via `HttpChatLLMAdapter` over `httpx` (strict `json_schema` with `json_object` fallback, tool calling, usage/cache telemetry, and secret-redacted errors). All three are selectable via `LLM_PROVIDER=ollama|nvidia|groq` or `--provider ollama|nvidia|groq` on `app`, `load`, `start`, and `run`, with provider-scoped `job_model_cache` namespaces.

## December 16, 2026 · Choosing NVIDIA for inference

The same approved sanitized résumé fixture was used for both attempts. NVIDIA completed in **43.27 s** across **5 calls**, recovered **8 of 9** expected roles, and returned **no unmatched role rows**. The Ollama attempt timed out at **74.85 s**. The private original was not sent. This measures one intake comparison on sanitized input, not a production workflow or perfect extraction.

The decision was to remove Ollama rather than keep a fallback, and use NVIDIA through LangChain's `ChatNVIDIA`. Ranking, factual checks, PDFs and form safeguards stay local. The catalog trial is restricted to the fixed synthetic check; an independently verified endpoint and enforced data-use guard are still needed for real candidate data. See the [current status](project-status.md) and [security](security.md#2-hard-pii-and-model-data).

## December 16, 2026 · From a résumé to one application

Dropping a PDF into the terminal or using `start` now connects intake to a Greenhouse search without a second command. The intended finish is a form the candidate can inspect and submit personally. Three different problems stood in the way.

**First, a faster parser could still damage the profile.** In a 45-run experiment on `qwen3.5:9b`, each variant saw the same long résumé five times. The control ran out of output space on every first attempt. Splitting the input by section recovered the time but duplicated entries on every run.

| Selected trial | Clean runs | First attempt hit the cap | Mean completion tokens | Mean time |
| --- | ---: | ---: | ---: | ---: |
| Earlier parser (v11) | 0/5 | 1/5 | 7,616 | 173.2 s |
| Compact schema (v12 control) | 0/5 | 5/5 | 16,034 | 386.5 s |
| Combined single-call changes (F1) | 3/5 | 5/5 | 14,817 | 409.7 s |
| Four-call prototype (F2) | 0/5 | 0/5 | 4,890 | 138.3 s |

The prototype turned three roles and three projects into six roles and four projects. A duplicate could inflate a match or put the same work under the wrong heading in a PDF. The [new parser](../src/job_automation/infrastructure/llm/resume_parser.py) separates work from projects only when both sections are recognizable, limits each response to its own fields, and combines compatible duplicates. Documents without reliable boundaries stay together. All attempts share a four-call budget. That trades some whole-document context for a smaller job per request. **The table measures the earlier experiment, not this new parser.**

**Second, filtering a job link did not find a job.** `--form-site greenhouse` could discard the wrong results but could not produce a Greenhouse result when the upstream search returned none. The [direct provider](../src/job_automation/infrastructure/search/greenhouse.py) reads public board listings and filters them locally. This costs some coverage: a promising listing with an ambiguous location or an unrelated application host may be left out. In return, the source and the destination are explicit. Preparing one top-ranked eligible posting keeps the first review manageable.

**Third, a filled form is not a submitted application.** The new entry point will only prepare local drafts when work authorization or sponsorship is unconfirmed. When the form is eligible, the terminal stops before the final submission and leaves the page available for review. That protects the final click, not every earlier action: a site can store a draft or accept a file during filling. The [runbook](runbook.md) keeps a document-only path for anyone who does not want that interaction.

### Why the test suite got smaller

The replay tests answered a useful but limited question: *can the rest of the pipeline process a good response it has already seen?* They could not tell us whether the local model would produce that response today. The old extraction score reached 1.0 while the v12 control above delivered zero clean runs.

`e225ce2` removed the seven replay suites and generated reports. `2012969` trimmed redundant mock-heavy tests. The recorded baseline at that point was 371 passed and 7 skipped across 40 files in 6.25 seconds. That is a historical measurement, not a release certificate. We kept checks for privacy, submission controls, persistence, grounding, document rendering and module boundaries. The [evaluation plan](testing-benchmarks.md) asks for separate evidence from intake, matching, PDF generation and browser forms.

### What the evidence covers

- **Historical Ollama run, synthetic résumé.** A three-page PDF passed through the actual `load` command with `qwen3.5:9b`. An early check got the counts right but lost dates and bullets. After the correction, one run preserved three positions, three projects, two education entries, one credential, the role dates, the credential year and all 15 role/project bullets. It used three calls, 605 completion tokens and 32.58 seconds, with no cap error. This was a different input from the 45-run trial, so the timings are not comparable.
- **Real CLI, simulated board responses.** A document-only check simulated three board reads, including one rate-limited response. In the expanded 20-posting case, the strongest match appeared outside the first ten. It was the only posting selected for tailoring. The browser stayed closed. This establishes selection in that scenario, not live access to those forms.

**Still to prove:** Complete 3–5 consecutive distinct, eligible postings in authorized conditions. Check the imported facts, read the generated PDFs, inspect the filled fields and confirm the stop before submission. An empty search, a parked form or an offline replay cannot stand in for that result.

## December 15–16 · Two ways to get a date wrong

A date like `2021–2022` has no month. The matcher used the shortest possible interval and could reject a qualified candidate. The PDF made the opposite mistake: it supplied January, a month the candidate had never claimed. We now use the midpoint of the possible interval for matching and preserve the exact date precision for the reader. An estimate can help compare postings without becoming a fact on a résumé.

The same live walkthrough exposed skills marked as future study turning into claimed experience, job-site metadata turning into requirements, and an ordinary **Save** button being mistaken for navigation. These fixes moved into deterministic checks. PR #58 also separated duplicate occurrences from unique postings and gave stalled forms explicit stop reasons. The report needs to explain *why nothing happened*, not just count the jobs that finished.

## December 14 · A form is more than a list of fields

A custom dropdown can display a label without accepting the value. The browser now checks available options and reads the selected value back. Routine fields come from the profile; a bounded model loop helps with unresolved non-sensitive questions. Credentials and verification codes stay behind opaque handles. A missing work authorization is a reason to stop, not a writing prompt. That decision rules out some unattended runs.

## December 13 · “A or B” is one requirement

Counting skills individually penalized candidates who met one of two valid alternatives. Matching now counts the group once, ranks required coverage before preferences and exposes the reason for a skip. On the writing side, a strong bullet still needs evidence from the right role. Each bullet cites a source fact; the document gate can request a targeted revision or park the posting before the browser opens.

## December 12 · Make an interruption recoverable

A terminal run can pause while someone reads a PDF or completes a CAPTCHA. A single long loop lost that context on exit. A LangGraph workflow with SQLite checkpoints now records progress separately from application outcomes. A visible Chrome window keeps verification in human hands. We set aside the planned web server and desktop shell to work on that one path first. A saved checkpoint still cannot tell us everything an external site persisted before a crash.

## December 10–11 · Spend model time where it helps

Search results often repeated the same descriptions. The pipeline began trimming boilerplate, checking obvious mismatches before inference and reusing extraction results by description hash. ReportLab took over page fitting, while the writer drafted from numbered facts. The terminal exposed metadata-only traces so a slow request could be diagnosed without copying a résumé into a log. This was also when the first replay charts appeared.

## December 1–9 · Start with the facts

The first boundary was between what the candidate confirmed and what the model could infer. A local profile, a skill catalog and Python rules for experience and eligibility came before broad site coverage. We separated those rules from storage, model and browser adapters so they could be tested without a live account. That choice made it possible to replace a search provider later without rewriting the matching rules.
