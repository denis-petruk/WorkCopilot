# Security and privacy

WorkCopilot holds a real person's résumé, contact details and application answers. This page says where that data goes, what stops it going further, and where the limits are. Read it before changing anything that touches a model, the browser, storage or logs.

---

## 1. The rules live in code

A prompt can be ignored, and a job description can contain instructions of its own. So each important rule is enforced in Python:

- No model ever receives raw passwords, OTPs or raw mailbox HTML. Contact details and hard identifiers are withheld or scrubbed before a request leaves ([section 2](#2-hard-pii-and-model-data), with its limits).
- No model ever gets a submit tool, a CAPTCHA-bypass tool, arbitrary JavaScript execution, or shell access. A model never sets a checkbox or radio button.
- Every irreversible action (submission, CAPTCHA completion, resolving missing legal answers) stops at a deterministic gate or human prompt.

---

## 2. Hard PII and Model Data

- **v1 provider: NVIDIA Build only.** Model calls go over HTTPS (`httpx`) to NVIDIA's chat-completions endpoint with `NVIDIA_API_KEY`. It is the code's default provider (`LLM_PROVIDER=nvidia`).
  - **What leaves the machine:** the rest of the résumé (employers, job titles, dates, projects, skills, education, city and country), the job descriptions and the form questions and options are sent to NVIDIA. Name, contact details, profile links and hard identifiers are withheld or removed first (below). There is no fully local mode in v1.
  - **Paused providers:** the local Ollama adapter (prompts stay on `127.0.0.1`) and the Groq adapter remain in the code, frozen, and come back after v1. Selecting them still works but is not checked in v1.
  - Whatever the provider, storage, eligibility matching, PDF rendering, Keychain secrets and submission controls stay local, and API keys are held in `SecretStr` and never logged or echoed in error messages.
- **Scrubbing:** `candidate/domain/privacy.py` (`extract_and_scrub_local_pii` and `redact_hard_pii`) strips contact details and sensitive identifiers (SSN/SIN, date of birth, passport or government IDs, criminal history, credit checks, drug tests, security clearances) from the résumé at `load` and from the résumé text given to the form writer.
- **`load`: the name comes first.** Before any model call, code must be sure of the owner's name: the first line is a plain capitalised name (no all caps, no accents) that the email address or a profile handle confirms, or a name the user confirmed earlier that the résumé contains. Otherwise `load` stops with `candidate:owner_name_required` and takes the full name from `--name`, a terminal prompt or `owner_name`; a name whose last word is not in the résumé is refused.
- **`load`: only work lines are sent.** `candidate/domain/contact_block.py` decides by code, and withholds by default. A line is sent only if it is under a work heading, or is a bullet, a dated line, a full sentence, or names a role or a school, and if it holds nothing that looks personal: an email (also spelled out), a phone-like digit run, a postcode, street or house-name shape, a social or messaging account, a contact label, family, birth, marital, religion, disability, union, citizenship, health or salary wording (English, French, German, Spanish, Portuguese, Russian), a referee, a page footer, or the name alone. "Contact", "References", "Personal details", "Declaration" and "Family" sections are withheld; after "Interests", "Additional information" or a heading it does not know, only lines that are clearly work are sent. Code reads the withheld lines for the profile (name, address, postcode, phone, email, links). A city is not guessed from an address: you are asked for it. The candidate's location is not sent in later requests either.
- **`load`: the owner checks before the first call.** Before the first model call for a newly loaded résumé, the app shows the exact lines that will be sent, the lines kept back, and any address behind a link token that later requests can carry. You can hold back more, or release a kept line, in the terminal or on the upload step of the local page. Nothing is preselected. A released line is shown again before it goes, with your name, phone numbers, emails, common postcodes and common ID numbers masked or redacted. Masking goes by patterns and can miss other ID numbers, an address or an unusual spelling, so read the line first. Without your answer nothing is sent (`candidate:send_review_required`), so a `load` with no terminal stops. The patterns above will miss some cases; this check is what catches them.
- **The profile is built from the approved text only.** Skills, project stacks, evidence checks and locations are read from the lines you let go, so a line kept back cannot come back through a later request. Uploading a new résumé replaces everything read from the old one with what the newly approved lines give, so nothing from a line you now hold back is carried over. Your contact details and answers stay. Marked lines are remembered as hashes and kept back again unless you release them.
- **An earlier profile is reviewed again.** A profile from a résumé loaded before this check may hold such lines. Until the résumé is loaded again, the guard sends nothing (`candidate:resume_review_required`). The reload keeps contact details and your answers and reads the rest afresh. Each document records which checked résumé it was written from. One written from an earlier check, or with no record, is never sent for a rewrite: rewrite or approve writes both again from the reviewed profile, and a resumed run that would fill a form with one stops.
- **A profile in an older format is not read.** It stays on disk, the guard sends nothing for it (`candidate:resume_upload_required`), and the profile from your next upload takes its place.
- **PDF headers.** The decoder splits the first page's header lines back into the blocks the layout shows, so a name is not read glued to an email or a second column.
- **Later requests carry no résumé header.** The form writer and résumé revision receive the tailored résumé from its first section on.
- **Egress guard (second line).** Every model port built in `entrypoints/bootstrap.py` is wrapped in `shared/egress.py` `EgressGuard`. Just before a request leaves, it replaces the candidate's known name, email, phone, street address, postal code, profile links and handles, plus any email address or phone number (a recruiter's in a job description too), with typed placeholders in system, user, tool-call and tool-result text. When it changes something and tracing is on, the trace records `egress.masked` with a count and the kinds, never the values. On clean sources it changes nothing about the candidate.
- **Placeholders never reach a document or form.** Model text containing one fails the document gate (`placeholder_in_output`) and is refused as a form value.
- **Limits.** Detection is by text pattern. A personal line with none of the signs above (a building name alone under a work heading, an address written in words) is shown for sending unless the owner marks it. Matching also misses nicknames, initials on their own, paraphrases, encodings and letter-spaced names. It may withhold a work line that looks personal (release it in the preview), and may mask a word that contains the candidate's name. Work lines still name employers, schools and dates, which can identify a person. Other hard identifiers typed as free text at review are not covered by the guard.
- **Zero-call form bypass:** On application forms, `hard_pii` fields are detected deterministically in Python (`forms/domain/fill.py`). They are filled privately from confirmed facts or parked for the user (`0` LLM calls). `LLMFormAnswerer` raises `HardPiiBlocked` if a hard-PII field is ever passed to it.
- **Private storage permissions:** Local databases, tailored PDFs, browser profiles, and JSONL traces live outside Git under `<app_data_root>` with user-only permissions (`0700` dirs, `0600` files) and atomic symlink-safe writes. The one exception is the anonymized run diary (see [section 6](#6-untrusted-content--sanitized-observability)), which is meant to be reviewed and committed.

---

## 3. The 3-Level Form Field Policy

When filling application forms, every visible field is routed into one of three strict tiers in Python:

| Level | Field Types | Who Answers | Safety Guarantee |
| --- | --- | --- | --- |
| **Level 1: Legal, sensitive & Hard PII** | Work authorization, visa sponsorship, citizenship, age, religion, marital status, EEO demographics, consent, attestations, arbitration and background-check agreements, salary, DOB, SSN/SIN, tax and government IDs, clearance | **Python / confirmed profile only** | `0` LLM calls and `0` LLM overrides. With no confirmed entry for the country, or `requires_sponsorship` unset, the question is left to the user: never "Yes" or "No" by default. Questions that combine authorization and sponsorship are answered only when both confirmed facts settle them. Consent, attestations, personal status and salary are answered only by the user or a saved answer of theirs. EEO uses the confirmed choice or the form's decline option. Never inferred from search location. One deterministic default: on `load`, the résumé address's home country is recorded as authorized with no sponsorship required (`0` LLM calls); a country that cannot be resolved records nothing, and no other country is inferred. A `profile` answer always overrides it and survives later `load` calls, and the user reviews every answer before Submit through `SubmissionGate`. |
| **Level 2: Open questions** | A required text box whose question code recognises as an open question about work, motivation or experience: it is in English and starts like one ("Why ...", "Describe ...", "Tell us about ...", "What interests you ...") | `FormOpenWriter` (`MODEL_WRITER`) or the form tool loop (`MODEL_FORM`) | Grounded strictly in hard-PII-redacted résumé context without the contact header; never invents employers, credentials, or metrics. Optional prompts are left empty. |
| **Level 3: Everything else** | Every choice, checkbox and radio button, yes/no, number, date and short factual field, every question in another language, and anything code does not recognise | **A confirmed fact by an exact rule, or you** | No model writes it. The check sits in the model's own tools (`fill_form_fields`, `draft_open_response`) as well as in routing, and the sensitive-term list is a second barrier. |

**Saved answers.** Code writes down and reuses only what it recognises. Notice period, how you heard, pay expectation and willingness to relocate are shared between employers. An authorization or sponsorship answer is kept for one employer and one posting country; with no known country it stays with its posting. Confirmed facts always win over a saved answer. Everything else, including attestations and statements to confirm in any language, is answered for one form and not written down. "Previously employed here" is answered from your employment history only when the question is about you and this employer.

**The checklist on a handed-over form** names each field the app could not fill, a required box left unticked and a required file the app does not have. When the app stops before the last page, it says that later pages were not checked and may hold legal questions.

Across Levels 2 and 3, person-name fields (first, last, preferred, candidate or applicant name) are filled from the confirmed profile only and refused to the model; name-pronunciation fields stay empty. Python refuses any URL (with or without a scheme), email or `@handle` that is not the candidate's own link or email, so a required link field with no profile link parks as `MISSING:` rather than receiving an invented value.

---

## 4. Human-Controlled Submission & CAPTCHA Handling

- **Terminal stop:** `start`, `run`, `run --resume` and interactive runs stop before the final submit reservation and click, even if a saved preference disables final review. `--no-submit` documents that choice explicitly. Review the browser, then press Enter in the terminal to release the session. This is not an offline mode: form fields and uploads can reach a site earlier. Use `--no-form` to avoid filling. A bounded `run --max-postings` form run is refused before any port, search or model call unless `--no-submit` is set, and the pipeline rejects bounded form ports without it as a second check.
- **Zero submit tools for models:** Neither `FormToolbox` nor `LangGraphFormToolLoop` registers any submit tool. The gate runs purely in Python at click time and fails closed. The sign-in tools also refuse (`final_application_page`) a control labelled as submitting an application, and any click on the final application page.
- **What counts as submitted:** a confirmation URL, or a confirmation line that was not on the page before the click. A "thank you" already on the form does not count.
- **No click step in the run graph:** the graph has no code that clicks Submit and calls no submit step on the form service. A filled form is recorded as `SUBMIT_UNCONFIRMED` before it is handed to you, so a crash or a stop never retries it.
- **Who clicks Submit.** The person does. No command turns on a programmed click: the form stage is always wired with `no_submit=True`, and `auto` raises an error if its form port is asked to submit.
- **Watching for the person's Submit.** In `auto` and on the local page, the app remembers the filled page (`ChromePage.arm_confirmation`), then only reads it. The posting is recorded as `applied` when a new confirmation appears or the person says they submitted. A closed tab never counts. It is marked `SUBMIT_UNCONFIRMED` before the person can click, so a crash does not offer it twice.
- **CAPTCHA human pause:** When a CAPTCHA or anti-bot challenge appears, the entire run pauses on the live Chrome tab (`900 s` timeout) so the user can solve it manually or park the posting. No solver tools or automated bypasses exist. An invisible reCAPTCHA badge alone (no visible challenge) does not pause the run; a visible challenge frame, a checkbox widget or another challenge provider still does.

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
- **No tool transcripts in run state:** the form tool loop runs without a checkpointer, so page text and tool results are not written to `run-state.db`.
- **Metadata-only traces:** `<app_data_root>/traces/YYYY-MM-DD.jsonl` (`0600`) records timestamps, workflow, model name, prompt version, token counts, latency, sanitized error codes, and `egress.masked` counts and kinds—never raw prompts, answers, PII, or secrets.
- **Anonymized run diary:** every `load` and `run` appends a Markdown entry to `docs/run-diary/YYYY-MM.md` in the source checkout (outside a checkout, `<app_data_root>/run-diary/`). It is built from an allow-list, not by redacting free text:
  - **May contain:** the command and its flags (provider, board slug, form site and posting limit as given; free-text values such as `--title` and `--location` only as `<set>`; never a path); the expected and actual outcome; stop reasons, failure codes and counts; model-call and document counts; prompt and schema versions; a posting as `<board slug>#<short hash>`; the exception class and up to five `src/` file:line frames; schema reasons and token counts; a fingerprint; and, for a form failure, the field id, label, type, option count and, for static option lists only, the option texts. Labels and static option texts come from the public page and are recorded verbatim, so one could echo a candidate fact; type-ahead lists record the count only, because their suggestions derive from the typed value.
  - **Never contains:** company names, job titles or URLs; profile, résumé or typed values; raw prompts or model responses; exception messages or local variables; emails, one-time codes, passwords or tokens. Labels and options are additionally masked for company, title, URL, email and long digit runs, and form values are redacted through the form's secret vault first.
  - **How it is written:** through the trace sink's append path, without following symlinks, with the file at `0600`. A failed diary write never changes a run's outcome or exit status. It is off when `JOB_AGENT_TRACE` is off.

---

## 7. The Local Web Page

The page shows personal data, so `entrypoints/web.py` treats other web sites and other hosts as hostile. `tests/entrypoints/test_web_security.py` checks each rule.

- Listens on `127.0.0.1` only. Every request needs a random secret of this launch, held in an `HttpOnly`, `SameSite=Strict` cookie. A link sets the cookie; each link works once and does not contain the secret.
- The `Host` header must be `127.0.0.1:<port>` (DNS rebinding); a POST also needs that `Origin` (cross-site posts).
- A strict Content Security Policy allows no external resource and no inline script; the script adds text with `textContent` only.
- No request is logged and no personal data goes into a URL. Uploads are size-limited and the temporary copy is deleted.
- The NVIDIA key goes to the OS keychain, or stays in memory; it is never sent back to the page or written to a file.
- There is no submit route.

Not covered: another program running as your own user can read your data with or without this page. The link handed to your browser is visible in the process list, so another user of the computer who uses it before your browser does would get in; your browser then says the link was already used.
