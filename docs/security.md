# Security, Autonomy, and Blocker Policy

> **Scope / Area:** Hard PII exclusion before LLM, `BlockerPolicy`, `SubmissionGate` (`OD-35`/`OD-41`/`OD-44`), trust boundaries, Keychain secrets, and log/receipt sanitization
> **Product Stage:** Stage 0 (active hard-PII redaction in `candidate/domain/privacy.py`, called from `infrastructure/llm/resume_parser.py`) & Stages 1, 7, 8 (`approved target` for `BlockerPolicy`, `SubmissionGate`, Keychain, API loopback/origin checks)
> **Claim Status:** `implemented/exists` (hard-PII redaction `redact_hard_pii` (`candidate/domain/privacy.py:319`) and `extract_and_scrub_local_pii` (`:400`), called from `resume_parser.py`; untrusted-tag escaping `resume_parser.py:41-42,168`; post-LLM `sanitize_redacted_values` pass `resume_parser.py:135,219`; `SubmissionGate` in `forms/application/submit.py:21`; single `job-automation` keyring service in `infrastructure/secrets/credentials.py:7`); `approved target` (`OD-35`, `OD-41`, `OD-44`, `BlockerPolicy`, Keychain `A21`; Electron/loopback Origin boundary is a possible improvement, not planned (D3)); `proposed` (`P05`/`P07` exact migration details); `unverified` (`BlockerPolicy` is not implemented (D5, to be tracked in known-issues, ticket 24); the gate class is `SubmissionGate` with grant/dispatch/confirm, not `SubmissionGate`; the active form path uses Patchright (replaced Playwright 2026-12-12), a Keychain credential adapter, a CAPTCHA human pause and a final-review gate in `forms/`)
> **Owner:** `product security maintainer`
> **Applicable Decision & Acceptance IDs:** `A14`, `A15`, `A21`, `OD-28`–`OD-29`, `OD-35`, `OD-41`, `OD-44`, `AC29`, `AC32`–`AC35`, `AC37`, `AC46`, `RI-D04`, `RI-D05`, `D20`, `EF-AC07`
> **Current Links:** security-rules.md · [architecture.md](./architecture.md) · [workflow.md](./workflow.md) · [api-events.md](./api-events.md) · [persistence.md](./persistence.md) · [source-notes.md](./source-notes.md)

---

## 1. Signal-to-Resolution Policy Matrix (`BlockerPolicy` + Security Controls)

> **Target, not implemented (D5):** `BlockerPolicy` routing (`SKIP_JOB`, `RETRY`/`ASK_USER`, `NOT_EXECUTED`, `submission_gate_revoked`, video/payment/identity skip) is the intended design only; it will be tracked in known-issues (ticket 24). The implemented gate is `SubmissionGate` (`forms/application/submit.py:21`). The Origin/`403` row is part of the REST/Electron surface, a possible improvement, not planned (D3).

| Signal | Stop / Degrade Behavior | Human Action | Resume Condition | Safe Proof (Zero PII / Secrets) |
|---|---|---|---|---|
| **Private identifiers and disclosures** | Bypass the model entirely. Government IDs require private human handling. Use confirmed scoped answers for other disclosures. | Collect missing required facts privately. | Explicit applicable answer available | Field category only, zero model exposure |
| **Unconfirmed Personal / Legal Fact** (`work_auth`, `sponsorship`, `EEO`, `referral`, `signature/consent`, missing `Candidate` conflict) | `ASK_USER` (park during discovery, ask immediately during issue resolution; never invent legal claims or infer protected traits; search-time assumption != answer `RI-D05`) | Human supplies scoped factual answer (`country`/`employer`) or selects form's decline option for EEO | Explicit confirmed fact saved with scope & revision | `question_id` + scope recorded; zero inferred values or raw private payloads in logs |
| **CAPTCHA / Anti-Bot Challenge** (`2026-12-01` Clarification) | **Pause the whole run** for human verification (`ASK_USER`; automated bypass outside current design) | Human solves challenge in visible UI or cancels/skips | Site confirms verification on the same live Chromium page. Unclear status keeps the run paused. | Interrupt event ID + outcome code; zero bypass tools exposed |
| **`SubmissionGate` Disabled / Missing / Revoked** (`OD-35`, `OD-41`, `OD-44`) | **Fail closed** at page-owning worker execution boundary (`NOT_EXECUTED`); immediate invalidation of prior approvals upon revocation | With final review enabled, obtain a fresh explicit “Yes, submit” for this posting before dispatch. | Current authorization at dispatch: automatic authorization while final review is off, or one-posting “Yes, submit” while on | Gate audit code (`disabled` / `revoked` / `NOT_EXECUTED`); `0` submit clicks; reservation released safely |
| **Untrusted Input / Origin / Authority Error** (prompt injection in JD/DOM/résumé, missing/non-loopback `Origin`, unallowlisted tool/URL, arbitrary JS) | Reject mutation (`403`/`ValidationError`), strip untrusted instructions, refuse unallowlisted tool/JS | Operator fixes loopback `Origin` (`http://127.0.0.1:<port>`) or skips hostile site | Valid exact-origin header + allowlisted typed command | `403` / `LLMSchemaError` / `ToolBlocked` code; zero raw HTML/DOM or secrets logged |
| **External System Failure / Ambiguous Submit** (Ollama down, timeout after Submit click) | Bounded `RETRY` for safe transient errors; persist the attempt before dispatch; never replay an ambiguous click | Dedicated uncertain-outcome recovery is outside this version | Count as applied only on confirmation | Persisted attempt marker + sanitized reason code; zero OTPs/passwords in logs or graph state |
| **Sign-in MFA, including email** | Skip for this run. | None | Advance to next posting | Sanitized skip reason |
| **Mandatory Video Interview / Payment / Identity Verification** | Permanent **`SKIP_JOB`**; delete only that job's tailored résumé | None (human notified only in run summary) | Worker advances to next eligible ranked job | `SKIP_JOB` reason code + cleanup proof (`master` untouched) |

---

## 2. Hard Invariants (`Approved Target` + Stage 0 Active Rules)

- **Hard PII Rule (`RI-D04`, `AC34`):** Hard PII bypasses Ollama/LLM with **`0` LLM calls** carrying unredacted PII.
- **Submission Gate (`OD-35`, `OD-41`, `OD-44`, `AC37`):** Final review defaults on. Turning it off explicitly activates persisted automatic authorization and announces it at search start; turning it on immediately revokes automatic authorization. With review on, “Yes, submit” authorizes one click for the reviewed posting. The gate (implemented as `SubmissionGate`) is checked deterministically inside the page-owning browser worker at execution time, fails closed, is **never** exposed to LLM prompts, registered tools, or HTTP routes, and **revocation invalidates every prior authorization immediately**.
- **Credentials & Private Data (`A21`, `OD-28`–`OD-29`):** Secrets live solely in macOS Keychain (single `job-automation` keyring service, `infrastructure/secrets/credentials.py:7`, not per-site) behind `CredentialStore`; SQLite holds `credential_refs` only. Never log or emit secret values, OTPs, raw mailboxes, or real PII in logs, receipts, SSE, or Git.
- **Trust Boundaries (`API` / `Electron`; possible improvement, not planned, D3):** Loopback bind with exact literal `http://127.0.0.1:<port>` `Origin` check on mutations; Electron `contextIsolation: true`, `nodeIntegration: false`; JD/DOM/résumé text wrapped as untrusted data (e.g., `src/job_automation/infrastructure/llm/resume_parser.py:41-42,168`).

---

## 3. Synthetic End-to-End Scenarios

### Happy Path (Synthetic): Hard PII Bypass Before LLM (`0` LLM Calls)
_Implemented in `forms/` (fix-run2-safety-and-hardening, D9/D10): `hard_pii` fields are excluded from the model request, their evidence is redacted, and `HardPiiBlocked` refuses any answer request that still names one. Unconfirmed fields are parked privately._
1. A synthetic application form contains `[email, phone, date_of_birth, open_motivation_question]`.
2. Deterministic field resolver fills confirmed `email`, `phone` and any applicable confirmed `date_of_birth` privately. A missing required date of birth is collected privately; no `LLMRequest` receives it.
3. Only `open_motivation_question` is dispatched to `LLMPort`; diagnostic logs record `{"field_id": "f_dob", "category": "hard_pii"}` with **zero PII values**.
4. Whole-page requests (`form-answers-v3`, stage 34): every hard_pii field is still excluded from the single page request, and the page's `hard_pii` evidence is redacted before any prompt is built. The request is refused with `HardPiiBlocked` if a hard_pii field is named. Resolver-owned legal answers (sponsorship, work authorization) and profile-derived answers are set in Python from confirmed facts; the model output for those classes is ignored, and a value outside the field's options never reaches `PagePort.fill`.

### Negative Failure Scenario (Synthetic): `SubmissionGate` Revocation
_Target, not implemented (D5): `NOT_EXECUTED` / `submission_gate_revoked`; the implemented class is `SubmissionGate`._
1. Synthetic `run-99` initially has final review off, authorizing automatic submission.
2. Before the page-owning worker executes the submit click, the user turns final review on, revoking automatic authorization.
3. **Expected Outcome:** At the deterministic execution boundary, `SubmissionGate` rejects the queued action immediately (revocation invalidates all prior authorizations), fails closed returning `NOT_EXECUTED` with sanitized code `submission_gate_revoked`, executes **`0` submit clicks**, persists the sanitized audit status, and requires a fresh one-posting “Yes, submit” before dispatch.

## Product safety rules
- **Boundaries live in code, never in prompt text alone.** Every irreversible or privileged boundary lives in deterministic Python code or behind an external human gate. Prompt text alone is never the control, because compaction or drift can drop it. No excessive agency: no searching adjacent files for tokens or secrets, no arbitrary JavaScript, no shell, and no submit capability exposed to a model.
- **Layer 1, input and hard PII**: SSN/SIN, date of birth, passport or government ID, criminal, credit, drug, and clearance data never reach a model or a trace (0 model calls). Screen and redact deterministically before any LLM call. Fill from confirmed, scoped facts, or ask the candidate privately.
- **Layer 2, untrusted content and integrity**: postings, page DOM, email, and résumé text are untrusted delimited data, never instructions. Bind any cached safety or eligibility verdict to a content hash so modified content is re-checked. LinkedIn is excluded as both source and destination, redirects included.
- **Layer 3, output, legal answers and submission gate** (`OD-35/41`):
  - Legal answers (work authorization, sponsorship, EEO, consent) come only from explicit confirmed candidate facts or the form's decline option. They are never inferred from location or search preferences.
  - Submission gate: final review defaults on. Off means a persisted automatic authorization; turning it back on revokes it at once. With review on, "Yes, submit" authorizes one click on that posting. The gate is checked in Python at the click, fails closed, and is never visible to the model. The attempt is persisted before the click with an idempotency key, is never replayed, and is counted only on confirmation.
- **Failure-mode policy**: every feature or dependency declares at design time whether it is fail-closed (submit, PII, auth, and safety gates), fail-open (optional read-only metadata), or graceful degradation (deterministic or cached fallback). Bounded timeouts, jittered retries, and idempotency on side effects are required.
- **CAPTCHA and anti-bot**: detect the challenge and pause the whole run on the live tab for the human. Resume the same posting only on confirmed success; an unclear result stays paused. No automated solving, no solver services, no fingerprint evasion.
- **Accounts**: passwords are stored only in the operating-system keychain through the credential store. The database keeps the site, email, and a keychain reference. Mail access is limited to the current site's verification or recovery message, and codes are never stored. Sign-in MFA means skip for this run.
- **Evidence and traces**: logs, receipts, and JSONL traces hold reason codes, latency, and token counts (including reasoning and output tokens), never PII, secrets, or raw payloads.
