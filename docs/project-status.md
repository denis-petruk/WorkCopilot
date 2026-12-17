# Project status

**v1.0 is not yet verified end to end.** The target is one `start` invocation with a résumé: automatic Greenhouse discovery, matching, tailored PDFs and a filled form with no final submission. This page tracks release scope. See [known issues](known-issues.md) for failure details and the [development diary](history.md) for the experiments behind these decisions.

**Inference decision:** NVIDIA only, through LangChain `ChatNVIDIA`. Drop Ollama and fallback; retain the deterministic pipeline locally. The removal is being prepared separately, not enabled in this checkout. Older builds still expose `--after-local`; it is superseded, not a supported migration path. The fixed catalog check does not enable real-data runs. A verified deployment and actual guarded end-to-end evidence are release blockers.

## What works and what is still unproven

| Stage | Available evidence | Missing evidence |
| --- | --- | --- |
| Intake | A [historical synthetic import and later sanitized NVIDIA comparison](history.md) established partial intake evidence. NVIDIA recovered 8 of 9 expected roles on the comparison fixture. | Verify all source roles, dates, skills and caveats on the target layouts and endpoint; a completed model call is not an intake pass. |
| Discovery and matching | `--greenhouse-board TOKEN` selects the direct JSON provider. A simulated three-board CLI test selected a posting beyond the first ten and prepared one set of documents. | Verify the direct route against authorized live listings. A filtered search returning no jobs is not a pass. |
| Tailoring | The document gate checks claims against candidate facts. ReportLab generates PDFs. | Inspect the rendered résumé and letter, including text extraction, date precision and page fit, on the target postings. |
| Forms | The terminal pauses for human verification and stops before submission by default. | Confirm the expected fields were filled and the stop was reached. A parked, skipped or failed posting does not qualify. |

## December 16: integrated synthetic evidence

One detached, guarded NVIDIA candidate passed a fully local rehearsal: an explicitly reviewed fictional applicant and one generated PDF, two in-memory Greenhouse listings, one eligible selection, two grounded one-page PDFs, and an isolated Chrome form. A simulated human-verification stop resumed in the same session, then the app handed off before Submit. No submit clicks, events, reservations, or applications. **Model outputs were test doubles; this was not real inference, live board validation, or a live employer form.** The detached checks passed 487 tests, Ruff and strict mypy. This test is not active in this checkout.

**First-use blocker:** A new PDF leaves the candidate `in_review`. The current `start` path can rank before tailoring rejects the unconfirmed candidate. The successful rehearsal explicitly confirmed the synthetic profile and work authorization using the normal local review flow, then used `start` with that same PDF. A first-use review step or an early actionable stop is still needed; never infer work authorization or auto-confirm on the user’s behalf.

**Discovery boundary:** The verified automatic route is the public Greenhouse jobs API for selected employer boards. JobSpy’s installed ten-source catalog does not authorize or demonstrate live search. Indeed is a legacy route with official partner restrictions; LinkedIn is adapter-only; the other eight are not integrated. The offline inventory neither searches those sites nor establishes support for their application forms. The separate Groq fixture preview is not a production provider or proof of a live run.

## Now: v1.0

1. **Verify the inference boundary and intake.** Verify the endpoint and data-use guard first, then test a synthetic 3–4 page document with an answer key. Require correct grouping, no cap errors or invented facts, and record calls and time against the agreed budgets.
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
