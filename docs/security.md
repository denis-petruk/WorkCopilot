# Security & Privacy Model

Because `job_automation` handles a real candidate's personal data, login credentials, email codes, and job applications, security is built into **deterministic Python code and human gates**—never left to prompt wording alone.

This guide explains the security boundaries you must preserve whenever you touch LLM adapters, browser automation, mail connectors, storage, or logs.

---

## 1. Core Security Principle: Boundaries Live in Code

Prompt instructions can drift or be attacked by untrusted text inside a job description or web page. Therefore, every high-risk boundary is enforced in deterministic Python:

- No model ever receives raw passwords, OTPs, raw mailbox HTML, or hard PII.
- No model ever gets a submit tool, a CAPTCHA-bypass tool, arbitrary JavaScript execution, or shell access.
- Every irreversible action (submission, CAPTCHA completion, resolving missing legal answers) stops at a deterministic gate or human prompt.

---

## 2. Hard PII and Model Data

- **Approved inference only:** The NVIDIA-only design uses LangChain's [`ChatNVIDIA` integration](https://docs.langchain.com/oss/python/integrations/chat/nvidia_ai_endpoints) behind `LLMPort`. Model prompts leave the Mac when using a hosted endpoint. Storage, deterministic decisions and rendering remain local.
- **Catalog trial boundary:** The [NVIDIA API Trial Terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf) and [catalog notices](https://build.nvidia.com/nvidia/nemoguard-jailbreak-detect) describe recording and restrictions on personal or confidential data. Use only synthetic or explicitly approved de-identified evaluation material. The shipped check is narrower: it sends only its fixed synthetic fixture and accepts no user document.
- **No real-data production claim:** Contact scrubbing does not anonymize employment history or work-authorization facts. Real candidate data requires independent verification of the deployment and its data-use terms plus an enforced application guard. A trial key, configuration value, or no-submit mode is not that approval.
- **Pre-LLM scrubbing:** `candidate/domain/privacy.py` (`extract_and_scrub_local_pii` and `redact_hard_pii`) strips contact details and sensitive identifiers—SSN/SIN, date of birth, passport or government IDs, criminal history, credit checks, drug tests, and security clearances—before text reaches any prompt.
- **Zero-call form bypass:** On application forms, `hard_pii` fields are detected deterministically in Python (`forms/domain/fill.py`). They are filled privately from confirmed facts or parked for the user (`0` LLM calls). `LLMFormAnswerer` raises `HardPiiBlocked` if a hard-PII field is ever passed to it.
- **Private storage permissions:** Local databases, tailored PDFs, browser profiles, and JSONL traces live outside Git under `<app_data_root>` with user-only permissions (`0700` dirs, `0600` files) and atomic symlink-safe writes.

---

## 3. The 3-Level Form Field Policy

When filling application forms, every visible field is routed into one of three strict tiers in Python:

| Level | Field Types | Who Answers | Safety Guarantee |
| --- | --- | --- | --- |
| **Level 1: Legal & Hard PII** | Work authorization, visa sponsorship, EEO demographics, consent/signatures, DOB, SSN/SIN, government IDs, clearance | **Python / confirmed profile only** | `0` LLM calls and `0` LLM overrides. Unconfirmed legal facts park for the user; EEO uses the confirmed choice or the form's decline option. Never inferred from search location. |
| **Level 2: Non-Legal Open Writing** | Free-text prompts ("Why this role?", "Tell us about a project") | `FormOpenWriter` (`MODEL_WRITER`) | Grounded strictly in hard-PII-redacted résumé context; never invents employers, credentials, or metrics. |
| **Level 3: Non-Legal Screening & Logistics** | Start date window, "How did you hear about us?", referral source, non-legal yes/no questions | Bounded form tool loop (`MODEL_FORM`, temp `0.0`) | Must pick an exact, valid, non-blocking DOM option verified in Python; biography/relationship answers follow profile facts only. |

---

## 4. Human-Controlled Submission & CAPTCHA Handling

- **Terminal stop:** `start`, `run`, `run --resume` and interactive runs stop before the final submit reservation and click, even if a saved preference disables final review. `--no-submit` documents that choice explicitly. Review the browser, then press Enter in the terminal to release the session. This is not an offline mode: form fields and uploads can reach a site earlier. Use `--no-form` to avoid filling.
- **Zero submit tools for models:** Neither `FormToolbox` nor `LangGraphFormToolLoop` registers any submit tool. The gate runs purely in Python at click time and fails closed.
- **Internal submit ledger:** For a separately authorized lower-level submission, `SubmitLedger.reserve` records an idempotency key in SQLite so a timeout, crash, or `run --resume` can never submit twice.
- **CAPTCHA human pause:** When a CAPTCHA or anti-bot challenge appears, the entire run pauses on the live Chrome tab (`900 s` timeout) so the user can solve it manually or park the posting. No solver tools or automated bypasses exist.

---

## 5. Credentials, Opaque Handles & Email Verification

`start` is limited to public Greenhouse forms and does not register accounts or sign in. The credential flow below describes the separate, general form pipeline.

- **OS Keychain only:** Site passwords and IMAP credentials live solely in the system Keychain under the `job-automation` keyring service (`infrastructure/secrets/credentials.py`). SQLite stores only the site, email, and Keychain reference.
- **Opaque `SecretVault` handles:** Inside the Auth + Form loop (`forms/application/toolbox.py`), the model never sees raw secrets—it passes ephemeral handles like `cred_1` or `otp_1` that Python resolves at the browser boundary. `otp_N` handles are purged immediately after entry, `vault.clear()` runs in `finally`, and `SecretVault.redact()` scrubs accidental matches from browser/tool errors.
- **Hidden-input protection:** Visible-only snapshots filter out hidden non-file inputs; attempting to fill a hidden password input fails closed (`PageError("hidden_input")`).
- **Safe email code retrieval:** `FallbackMailPort` tries `McpMailAdapter` (JSON-RPC 2.0 over stdio with `shell=False` or HTTP with redirects and proxy env disabled) and falls back to `ImapMail`. Sender-domain matching (`site_domain`) and code extraction run purely in Python—email subjects and bodies never enter LLM prompts.
- **Unsupported auth fails closed:** Secondary 2FA (TOTP/SMS/push) and OAuth/SSO-only portals skip immediately (`form:skipped:MFA`, `form:skipped:SSO_ONLY`) with `0` LLM, mail, or submit calls.

---

## 6. Untrusted Content & Sanitized Observability

- **Prompt-injection framing:** Résumé text, job descriptions, and DOM labels/options are stripped of conflicting fence tags and wrapped in explicit `<untrusted_*>` delimiters before any prompt is built. LinkedIn is excluded as both a search source and an application destination (including redirects).
- **Value-free browser errors:** `ChromePage` maps third-party Patchright exceptions into value-free `PageError` codes (`browser_error`, `browser_timeout`, `target_closed`) with no chained `__cause__`/`__context__`, ensuring a typed password or personal field value can never leak into a traceback or log.
- **Metadata-only traces:** `<app_data_root>/traces/YYYY-MM-DD.jsonl` (`0600`) records timestamps, workflow, model name, prompt version, token counts, latency, and sanitized error codes—never raw prompts, answers, PII, or secrets.
