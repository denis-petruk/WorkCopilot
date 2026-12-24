# Security and privacy

WorkCopilot holds a real person's résumé, contact details and application answers. This page says where that data goes, what stops it going further, and where the limits are. Read it before changing anything that touches a model, the browser, storage or logs.

---

## 1. The rules live in code

A prompt can be ignored, and a job description can contain instructions of its own. So each important rule is enforced in Python:

- The app holds no site passwords and reads no mail. Contact details and hard identifiers are withheld or scrubbed before a request leaves ([section 2](#2-hard-pii-and-model-data), with its limits).
- No model ever gets a submit tool, a CAPTCHA-bypass tool, arbitrary JavaScript execution, or shell access. No model gets any tool at all: it returns text, and code decides what happens with it.
- The one step that cannot be undone, Submit, is the person's unless they turn on auto submit, which is off at every start. Code presses it then, never a model. A legal answer the person has not given is left empty.

---

## 2. Hard PII and Model Data

- **One provider: NVIDIA Build.** Model calls go over HTTPS (`httpx`) to NVIDIA's chat-completions endpoint with `NVIDIA_API_KEY`.
  - **What leaves the machine:** the rest of the résumé (employers, job titles, dates, projects, skills, education, city and country), the job descriptions and the form questions and options are sent to NVIDIA. Name, contact details, profile links and hard identifiers are withheld or removed first (below). There is no local model mode.
  - Storage, eligibility matching, PDF rendering, Keychain secrets and submission controls stay local, and API keys are held in `SecretStr` and never logged or echoed in error messages.
- **Scrubbing:** `candidate/domain/privacy.py` (`scrub_pii` and `redact_hard_pii`) strips emails, phone numbers and sensitive identifiers (SSN/SIN, date of birth, passport or government IDs, criminal history, credit checks, drug tests, security clearances) from the résumé when it is uploaded and from the résumé text given to the form writer.
- **The name comes first.** Nothing is sent until the page has the owner's name. It takes the name confirmed earlier, if the new résumé contains it, or else the one code finds in the first lines. If there is none it asks, and a name that is not in the résumé is refused. The check screen shows the name in a field, next to the lines that would be sent. Code can get the name wrong, so look at it: a real name it missed stays in those lines. If you correct it there, the lines are hidden again with the new name and shown to you once more, and nothing is sent in between. Later requests hide the name you confirmed.
- **Only work lines are sent.** `candidate/domain/contact_block.py` decides by code, and withholds by default. A line is sent only if it is under a work heading, or is a bullet, a dated line, a full sentence, or names a role or a school, and if it holds nothing that looks personal: an email (also spelled out, bracketed or encoded), a phone-like digit run, a postcode, street or house-name shape, a social or messaging account, a line that is only a web domain, an ID document, bank or card number, a birth date or age, a contact label, family, birth, marital, religion, ethnicity, disability, union, citizenship, sponsorship, health, criminal-record or salary wording (English, French, German, Spanish, Portuguese, Russian), a referee or another person after a label such as "Supervisor:", a page footer, or the name alone. "Contact", "References", "Personal details", "Declaration" and "Family" sections are withheld; after "Interests", "Additional information" or a heading it does not know, only lines that are clearly work are sent. After a private label (a clearance, a criminal or medical record, a government ID) the lines up to the next heading stay too, and are listed as kept. A bullet about software named after one ("Security clearance portal") is work. Code reads the withheld lines for the profile (phone, email, links). You type your address and city yourself. The candidate's location is not sent in later requests either.
- **Nothing is sent before the button.** The check screen shows how many lines will be sent and how many stay. Both lists open to the exact lines, and the owner can tick any line to keep it back. A kept line can be ticked to be sent, except one in a contact, references or personal-details section, one with a contact, identifier or anyone's name, one about health, religion, family status, ethnicity or a criminal record, and a short line right beside a contact. A job or software named after such a word ("Nurse, Children's Hospital, 2015 - 2019") can be ticked. `classify` refuses those even if the request is forged, and the page answers with an error. Until **Find me jobs** is pressed the résumé is read by code only (`candidate:send_review_required` is the guard in code). The patterns above will miss some cases; these lists are what catches them, so open them the first time.
- **The profile is built from the approved text only.** Skills, project stacks, evidence checks and locations are read from the lines you let go, so a line kept back cannot come back through a later request. Uploading a new résumé replaces everything read from the old one with what the newly approved lines give, so nothing from a line you now hold back is carried over. Your contact details and answers stay. Marked lines are remembered as hashes and kept back again.
- **An earlier profile is reviewed again.** A profile from a résumé loaded before this check may hold such lines. Until the résumé is loaded again, the guard sends nothing (`candidate:resume_review_required`). The upload keeps contact details and your answers and reads the rest afresh. Documents are written fresh for each job and never reused, so none can come from an older résumé.
- **A profile in an older format is not read.** It stays on disk, the guard sends nothing for it (`candidate:resume_upload_required`), and the profile from your next upload takes its place.
- **Characters are made plain first.** Right after decoding, invisible characters are dropped and full-width, bold "mathematical" and no-break forms become ordinary ones, so a rule cannot miss what a person reads.
- **Later requests carry no résumé header.** The form writer and résumé revision receive the tailored résumé from its first section on.
- **Egress guard (second line).** Every model port built in `entrypoints/bootstrap.py` is wrapped in `shared/egress.py` `EgressGuard`. Just before a request leaves, it replaces the candidate's known name, email, phone, street address, postal code, profile links and handles, plus any email address or phone number (a recruiter's in a job description too), with typed placeholders in every message. When it changes something and tracing is on, the trace records `egress.masked` with a count and the kinds, never the values. On clean sources it changes nothing about the candidate.
- **Placeholders never reach a document or form.** Model text containing one fails the document gate (`placeholder_in_output`) and is refused as a form value.
- **Limits.** Detection is by text pattern. A personal line with none of the signs above (a building name alone under a work heading, an address or a phone number written in words) is sent unless the owner marks it. The patterns know mostly English, French, German, Spanish, Portuguese and Russian forms, and not all of those: on 163 invented lines from other countries, written after the rules were final, 47 still went through, mostly foreign street names and ages without a label. All of them were visible in the list on the check screen. Matching also misses nicknames, initials on their own, paraphrases, encodings and letter-spaced names. It may withhold a work line that looks personal; the owner can release it unless it falls under the exceptions above. Some work lines cannot be released: a ticket or certificate number that looks like an ID, and an employer whose name looks like an address ("Harbour Street Studio, 2014"). It may also mask a word that contains the candidate's name. Work lines still name employers, schools and dates, which can identify a person.
- **Identity fields on forms** are recognised in Python (`forms/domain/fill.py`), filled from confirmed facts or left empty for the owner, and never reach a model.
- **Private storage permissions:** The uploaded résumé file is not stored. Versions before 2026-12-23 kept a copy under `artifacts/`; those files stay until you delete them. Tailored documents live in a private temporary folder that is deleted when the search ends, also when you stop it. Versions before 2026-12-24 kept them under `output/`; those files stay until you delete them. Local databases, browser profiles, and JSONL traces live outside Git under `<app_data_root>` with user-only permissions (`0700` dirs, `0600` files) and atomic symlink-safe writes.

---

## 3. The 3-Level Form Field Policy

When filling application forms, every visible field is routed into one of three strict tiers in Python:

| Level | Field Types | Who Answers | Safety Guarantee |
| --- | --- | --- | --- |
| **Level 1: Hard PII and what only you know** | Age, religion, marital status, EEO demographics, health, current salary, DOB, SSN/SIN, tax and government IDs, clearance | **You** | `0` LLM calls. The question itself is not sent. EEO uses the form's decline option. The rest is left empty and listed. |
| **Level 2: Legal status and terms** | Right to work, sponsorship, citizenship, non-compete, contact with the employer, start date, GPA, I-9 | **Code**, from what the résumé states, else by a [fixed rule](responsible-ai.md#answers-that-follow-from-a-rule) | `0` LLM calls. An answer from a rule is marked as assumed. An option that adds a reason such as "with a permit" is not picked. |
| **Level 3: What binds you** | Privacy notices, consents, "I certify", arbitration, background-check agreements | `FormOpenWriter`; code types your name as a signature | Listed first before Submit, and you can change them in Chrome, unless auto submit is on. A box without words stays empty. This is my rule since 2026-12-23; [decision 30](decisions.md#30-the-model-may-agree-the-owner-removes) says what it risks. |
| **Level 4: Other required fields** | Open questions, choices and short facts, in English, on none of the lists above | `FormOpenWriter`, one `MODEL_WRITER` call per form | Uses the résumé without identifiers or the contact header, and facts from the profile. Code refuses an option that is not listed, a past job at the hiring company and more years than the career has. Every answer is listed before Submit; with auto submit on, nobody reads that list. Optional questions are left empty. |
| **Level 5: Everything else** | Person names, links, questions in another language and anything the model returned empty or code refused | **A confirmed fact by an exact rule, or you** | No model writes it. |

**Nothing is asked during a run.** What stays empty is listed at the Submit stop, with the answers a model gave.

**The checklist on a handed-over form** names each required field the app could not fill, a required box left unticked and a required file the app does not have.

Across Levels 3 and 4, person-name fields (first, last, preferred, candidate or applicant name) are filled from the confirmed profile only and refused to the model; name-pronunciation fields stay empty. Python refuses any URL (with or without a scheme), email or `@handle` that is not the candidate's own link or email, so a required link field with no profile link stays empty and is listed.

---

## 4. Human-Controlled Submission & CAPTCHA Handling

- **The handover:** the app fills the form in a Chrome without a window. When you are needed it opens the same form in a window, filled with the same answers. The page lists what to check, and you press Submit there. This is not an offline mode: form fields and uploads can reach a site earlier.
- **Who presses Submit:** you do, unless you turn on auto submit on the page. It is off at every start and no setting changes that. A model never can.
- **Auto submit:** one place in the code clicks, once. It does not click when a field is empty, an answer is only assumed or a human check shows, and it counts a form as sent only when the site confirms it. `tests/architecture/test_no_programmed_submit.py` lists every place the code can act on a control. With it on, nobody reads the answers and agreements before they are sent.
- **What counts as submitted:** a confirmation URL, or a confirmation line that was not on the page before the click. A "thank you" already on the form does not count.
- **Watching for the person's Submit.** The app remembers the filled page (`ChromePage.arm_confirmation`), then only reads it. The posting is recorded as `applied` when a new confirmation appears or the person says they submitted. A closed tab never counts. It is marked `SUBMIT_UNCONFIRMED` before anyone can click, so a crash or a stop does not offer it twice.
- **CAPTCHA:** it is never solved or bypassed. A check on a filled form is listed at the Submit stop, and you pass it before you submit. A check that hides the form costs that job, with the reason. No page is moved on while a check shows. An invisible reCAPTCHA badge alone is not treated as a check.

---

## 5. Sign-in Pages and the Model Key

- **No accounts:** the app does not register, sign in or read mail. A page that asks for a sign-in is left untouched and the posting is skipped as `ACCOUNT_REQUIRED`, with no model call.
- **One secret:** the NVIDIA key saved from the local page goes to the system keychain under the `job-automation` service (`entrypoints/_owner.py`), and API keys are held in `SecretStr` and never logged or echoed.

---

## 6. Untrusted Content & Sanitized Observability

- **Prompt-injection framing:** Résumé text, job descriptions, and DOM labels/options are stripped of conflicting fence tags and wrapped in explicit `<untrusted_*>` delimiters before any prompt is built. LinkedIn is excluded as both a search source and an application destination (including redirects).
- **Value-free browser errors:** `ChromePage` maps third-party Patchright exceptions into value-free `PageError` codes (`browser_error`, `browser_timeout`, `target_closed`) with no chained `__cause__`/`__context__`, ensuring a typed personal field value can never leak into a traceback or log.
- **No page text on disk:** the graph keeps its state in memory only, and that state holds keys and field labels, not values.
- **Metadata-only traces:** `<app_data_root>/traces/YYYY-MM-DD.jsonl` (`0600`) holds one line per model call and per step of the graph: timestamp, run and request ids, workflow, schema or prompt name, configured model name, prompt version, token counts, latency and the error type. Form and `egress.masked` lines hold counts and reason codes. No line holds a prompt, an answer, text from the posting, PII or a secret.

---

## 7. The Local Web Page

The page shows personal data, so `entrypoints/web.py` treats other web sites and other hosts as hostile. `tests/entrypoints/test_web_security.py` checks each rule.

- Listens on `127.0.0.1` only. Every request needs a random secret of this launch, held in an `HttpOnly`, `SameSite=Strict` cookie. The link sets the cookie, works once and does not contain the secret.
- The `Host` header must be `127.0.0.1:<port>` (DNS rebinding); a POST also needs that `Origin` (cross-site posts).
- A strict Content Security Policy allows no external resource and no inline script; the script adds text with `textContent` only.
- No request is logged and no personal data goes into a URL. Uploads are size-limited, and the file stays in memory.
- The NVIDIA key goes to the OS keychain, or stays in memory; it is never sent back to the page or written to a file.
- There is no route that submits a form. One turns auto submit on, and it needs the same cookie and `Origin` as every other change.

Not covered: another program running as your own user can read your data with or without this page. The link handed to your browser is visible in the process list, so another user of the computer who uses it before your browser does would get in; your browser then says the link was already used.
