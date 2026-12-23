# User & Troubleshooting Runbook

This is the practical day-to-day guide for running WorkCopilot locally—how to prepare your environment, what to do when a run pauses, how to resume safely, and how to inspect your local SQLite database without touching live data.

---

## The browser page

`python -m job_automation web` (or a double-click launcher in the repository root) serves a page on `127.0.0.1` and opens it. `--port` fixes the port; `--no-browser` only prints the link.

- **Key:** pasted once and stored in the OS keychain. Without a keychain it lasts until you quit. A key in `.env` or the shell is used as it is.
- **Facts:** upload a PDF with your full name, correct what was read, and confirm. Salary is not stored; it is asked when a form needs it.
- **Decisions:** the page shows one at a time. **Stop** releases whatever is waiting.
- **Review:** approve both documents, rewrite the résumé or the letter, or skip the job. Typed change requests are not read, so none is asked for.
- **Choice questions:** options the form offers (lists, radio buttons, tick boxes) are shown as buttons. Work authorization and sponsorship are filled from your confirmed facts only when the question is worded in a known way; anything else is asked.
- **Fields you complete:** when a box cannot be filled (a city list with no single exact match, or a control that rejects the value), the form is still handed to you (web page and `auto`) with the list "These are still empty. Fill them in yourself in Chrome". Fill them, check the rest, and click Submit.
- **Show my saved answers:** salary expectation, notice period, how you heard and willingness to relocate are asked once and used for every employer, unless the question names one. Work authorization and sponsorship answers are kept per employer and posting country. Everything else, including attestations and consent, is asked on each form and not written down.
- **Who writes what:** a model drafts only open text questions such as "Why do you want to work here?". Dropdowns, yes/no and factual fields are filled from your confirmed profile or asked of you, so expect a few more questions.
- **Put aside:** while no search runs, the page lists the jobs left alone (skipped, closed, parked), why, and **Bring it back**. A job that may have been submitted also has **I sent this one**.
- **Quit:** press Ctrl-C in the launcher window or close it. Each link works once: your browser stays signed in, and a link from an earlier start no longer works.

## Before You Start (Preflight Checklist)

1. **NVIDIA Build (the only v1 provider):** set `NVIDIA_API_KEY` in `.env` (or shell exports). NVIDIA Build is the default provider (`LLM_PROVIDER=nvidia`). Default model: `nvidia/nemotron-3.5-lightning-30b-a3b` (`NVIDIA_MODEL`). Résumés and letters use `nvidia/nemotron-3.5-super-vl-120b-a12b` (`NVIDIA_WRITER_MODEL`); reading postings can be moved with `NVIDIA_EXTRACT_MODEL`. An empty value, or a model that answers 403, 404 or 5xx, means `NVIDIA_MODEL` is used.
   - **Paused providers (not checked in v1):** Ollama and Groq still run with `--provider ollama|groq`, but known limits make them unfit for v1: on the Groq free tier (8,000 tokens per minute) a multi-page `load` gets HTTP 429, reported as `resume:transport`; local `qwen3.5:9b` returns no education or credentials on `load`. They come back after v1.
2. **Google Chrome installed:** Browser form filling drives your locally installed Chrome via Patchright with a private persistent browser profile.
3. **Isolate testing when experimenting:** Set `JOB_AGENT_APP_DATA_ROOT` to a dedicated directory outside the checkout if you want to keep test data separate from your main profile.

### One command: `auto`

```bash
.venv/bin/python -m job_automation load /path/to/resume.pdf   # once, or after the résumé changes
.venv/bin/python -m job_automation auto
.venv/bin/python -m job_automation auto --watch 60            # search again every 60 minutes
```

`auto` searches, scores, writes the documents, fills the form and goes on to the next posting until nothing is left. `start /path/to/resume.pdf` loads the file and leads into the same run when work authorization and sponsorship are confirmed for the search country.

It stops for four things only:

1. **Each résumé and cover letter:** `a` approve, `r` or `l` rewrite one, `s` skip the job for good, `q` stop the run. If tailoring still fails its checks, you get your unchanged master résumé, rendered by code and flagged `fallback_master_resume`; a letter that failed is left out, never invented.
2. **Questions only you can answer:** work authorization and sponsorship for the search country (asked before scoring; yes or no), and required form fields the profile cannot fill (asked after the round's postings; the form is then filled again). Press Enter to leave one blank; it is not asked again in that run and nothing is assumed.
3. **A CAPTCHA:** solve it in the open Chrome window, then confirm in the terminal.
4. **Submit:** you click it in Chrome, then press Enter. The posting is recorded as `applied` (`OWNER_SUBMITTED`) only when a confirmation page appears or you say you submitted; if you answer that you did not, it is kept aside (`NOT_SUBMITTED`). A posting handed to you is marked before you can click (`SUBMIT_UNCONFIRMED`), and no later error or crash changes that into something retried. No code path clicks Submit.

Stopping is not an answer. If you stop or the run fails at the Submit step, the next `auto` asks "Did you submit your application for X at Y?": yes records it `applied`, no offers the form again, Enter leaves it. A run stopped at a CAPTCHA offers that job again.

A job that matches an earlier application (same company, title and location, near-identical description; "Inc." or "(Remote)" make no difference) under a new posting id is not reviewed or filled until you answer "Apply again?" with yes. It is checked at the review and again before the form, so twins and reopened postings are caught too. The database keeps a small fingerprint of each application for this, so deleting run folders does not lose it.

It ends when nothing is left, at today's limit (`JOB_AGENT_DAILY_APPLICATION_CAP`, default 10 submitted applications), after three rounds that settle nothing, when you quit a review, or on `Ctrl-C`. When the model service or every job board is rate limiting or down, each request is retried after 5, 15 and 45 seconds (or the `Retry-After` it sends, up to 120); then the run pauses 5, 15 and 30 minutes before giving up. Nothing is counted against a posting during an outage. Boards that could not be read are counted in the round's summary.

- **Search terms:** `--title` and `--location`, else `JOB_AGENT_RUN_TITLE` / `JOB_AGENT_RUN_LOCATION`, else the profile. Titles come from the profile with 0 model calls: role families from your position titles and skill clusters, your own titles, and none more senior than your experience supports. A search location is never evidence of work authorization.
- **Sources:** by default the shipped catalog of public Greenhouse boards, stored in the app database on first use. Each round reads it again. Boards are listed without job descriptions. `JOB_AGENT_GREENHOUSE_CONCURRENCY` (1–32, default 8) caps parallel board requests; `JOB_AGENT_GREENHOUSE_BOARDS` or `--greenhouse-board` replaces the catalog with 1–5 public board slugs for debugging. The Indeed search was removed.
- **Eligibility:** on `load`, when the résumé address names a recognizable country, that country is offered as a suggestion. It answers nothing until you choose yes or no yourself, on the web profile page, in **2. View / edit profile** (or `profile`), or when `auto` asks. Denied or expired authorization stops `start`.
- **One run at a time:** `auto` holds the run lock across rounds. It keeps no checkpoint; run it again and settled postings are not offered twice.

### Pick a public Greenhouse board

Without `--greenhouse-board`, `run` searches the whole catalog; pick a board only to debug one site, or for a bounded `--max-postings` run, which still needs one (see known issues). Use the board slug from the public job page. For a path like `/exampleco/jobs/123` the token is `exampleco`. Replace `TOKEN` below with that slug, not an API key, full URL or job ID. Use 1–100 letters (ASCII), digits, underscores or hyphens per slug. To search multiple boards, pass up to five slugs joined by commas without spaces.

- `--greenhouse-board TOKEN` (debug) searches these public boards instead of the catalog. `--form-site greenhouse` filters application destinations; it does not select the source.
- `--location CA` searches the whole country: onsite and hybrid places in it, remote open to it, and region-wide remote ("Remote - North America", "Americas", "Anywhere"), where the job description decides the country. Remote limited to another country is rejected. `--location "Toronto, ON, CA"` keeps onsite and hybrid postings in that city only.
- Leave `--title` out to search from the profile, or pass a phrase present in the listing. A posting whose link points to the employer's own site opens Greenhouse's embedded form for the same job. Applied, parked and skipped postings are removed before the batch of 20 is cut, so each run sees new ones; `nothing_left: true` in the summary means no unhandled posting matched on the boards that answered.
- If a board has no matches, check the title, location and link format. A failed board request is not the same as a successful search with no eligible jobs. Stop on access denial or a rate limit.

### Optional: stop at the PDFs

The commands below are for verified deployments only. `--no-form` stops browser filling, not inference.

Loading a changed résumé replaces what was read from the old one (work history, projects, skills, education, credentials, languages, links and summary), including any change made to those entries. Your answers stay, and so does every contact detail you typed or confirmed; the new résumé only fills the empty ones, so check them on the profile page. Confirm the profile again before a run. Loading the same file and sending the same lines changes nothing. A profile saved in an older format is not read (`candidate:resume_upload_required`): load the résumé again.

If a command stops with `candidate:resume_review_required`, the profile was made before lines were checked: run `load` on your résumé again. Replace the path with a synthetic résumé. If `load` stops with `candidate:owner_name_required`, nothing was sent: give the name as the résumé writes it (`--name "Full Name"`). Then `load` lists the lines it keeps back and the lines it will send; type the numbers of any that are personal, `+` and a number to release a kept line (the lists are then shown again), press Enter to send, or `q` to stop. Review the profile summary after `load`; its `Missing:` line lists what to add with `review`. If roles are missing, entries repeat, or project counts are wrong, correct the import before matching.

```bash
.venv/bin/python -m job_automation load /path/to/resume.pdf
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --no-form
```

Check the PDFs against the source profile and posting. A skipped or parked posting may not produce any documents; inspect its reason in the report.

To check documents on a few postings without touching application history, add `--max-postings N` (1–3) with exactly one board:

```bash
.venv/bin/python -m job_automation run --provider nvidia --greenhouse-board TOKEN --title "Software Engineer" --location CA --max-postings 3 --no-form
```

The run scores the first N distinct postings that board returns (skips are not refilled), writes PDFs and the report to a new per-run folder, and records no applied/skipped history or checkpoint, so it cannot be resumed. The flag requires `--no-form` or `--no-submit` (see the bounded form check below) and a fresh run; with `--resume`, or with a form run that could reach Submit, it stops with `run:invalid_document_run`. A posting reaches `document_ready` only after the document gate passes and its résumé PDF is written. On NVIDIA each posting may use at most four document model requests (retries and revisions included); a fifth is refused before sending, and every request is recorded first in the private trace. A "change résumé/letter" request at document review is not sent to the writer in a bounded run; the posting parks instead.

### Form check: stop before submission

Use this model-dependent workflow only on a verified deployment.

Only use a board where you have permission to test. A form may store field values, upload files or start authentication **before** the final submit click. `--no-submit` does not prevent those actions. When in doubt, keep `--no-form`.

```bash
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --form-site greenhouse --no-submit
```

The terminal stops before submission even if you omit `--no-submit`. Review the filled form in Chrome, then press Enter in the terminal to release the browser. Do not press Enter before you finish reviewing. Check `form_reasons` for `NO_SUBMIT` in the run report. Verify the fields too: an empty search, early cancellation or parked form is not a successful check.

To check the form on a few postings from one board, without touching application history, start from a fresh profile and confirm it before the run:

```bash
.venv/bin/python -m job_automation reset --yes
.venv/bin/python -m job_automation load /path/to/resume.pdf --provider nvidia
.venv/bin/python -m job_automation profile
.venv/bin/python -m job_automation confirm
.venv/bin/python -m job_automation run --provider nvidia --greenhouse-board TOKEN --title "Software Engineer" --location CA --form-site greenhouse --no-submit --max-postings 3
```

- **Confirm first:** a bounded run needs a confirmed profile; otherwise it stops with `run:unconfirmed_candidate`. Check the `Work auth` line after `load` and correct it in `profile` before `confirm`.
- **Title:** without `--title` or `JOB_AGENT_RUN_TITLE` the profile's search plan is used; an explicit title is matched as a whole phrase.
- **Location:** a country code alone (`CA`) searches the whole country and remote open to it; `City, Region, CC` (for example `Toronto, ON, CA`) finds onsite and hybrid postings there. Any other shape stops with `run:invalid_document_run`.
- **Per posting:** each processed posting opens its form, fills it and stops with `form_status: cancelled` and `NO_SUBMIT` in `form_reasons`. Review each form before you press Enter: its Chrome window closes when the next posting opens, so only the last form stays open after the run.
- **A failing posting is parked, not the run:** in a bounded run, a model timeout or schema failure while scoring or writing one posting, a PDF the charset cannot render, or a form dropdown option or field that cannot be found parks only that posting, with a reason such as `tailor:schema_invalid`, `extract:timeout` or `form:option_not_found`. The run goes on to the next posting and ends normally; the report's next step lists each parked posting and its reason, and the run diary records the issue as before. Provider, authentication, rate-limit, storage and any other error still stops the run with `error`. A draft that fails validation is retried once before the posting is parked (one extra model call).
- **Budget:** documents keep the four-request limit above; the form stage may use up to ten model calls per posting, tool calls included. Every call is recorded in the private trace with its posting number.
- **What the model may fill:** only empty required non-legal fields. Optional fields are filled from your profile or left empty, never written by the model. Names come from your profile. A link, email or handle that is not your own is refused, so a required link field with no profile link parks as `MISSING:`.

### Check that one bad posting does not end a bounded run

A bounded run should park a posting whose model call fails and carry on with the next one. You can see this on a real run without waiting for a lucky failure: make the model time out on purpose by setting the model timeout to one second. The provider is real, the call is real, and it really times out.

```bash
JOB_AGENT_LLM_TIMEOUT_S=1 .venv/bin/python -m job_automation run --provider nvidia --greenhouse-board gitlab --form-site greenhouse --title "engineer" --location CA --no-submit --max-postings 3
```

What you should see: exit code 0, `stopped` is not `error`, the counts show every screened posting as `parked`, and the next step lists each one with a reason such as `extract:timeout`. The run diary has one issue entry per parked posting. Nothing is submitted and no form is opened in this check, because every posting fails before it gets that far.

For comparison, the same command on the code before this change ended with `stopped=error` and exit code 1 after the first posting, and the other two postings were never looked at. Do not leave the one-second timeout set in your shell, since every normal run would then time out.

Two more real failures you can produce on purpose, with the same expectations (exit code 0, the posting parked with a reason, the run goes on):

- **Writing step:** set `JOB_AGENT_WRITER_TEMPERATURE=2`. The model then returns broken JSON, the draft is tried a second time, and the posting is parked as `tailor:schema_invalid`. The private trace shows exactly two draft dispatches for that posting.
- **Form step:** run a posting whose required field cannot be filled. Pipe an approval into the run (`printf 'a\n\n\n' | ...`) so the document review does not end the run at the end of input; the form then parks as `form:option_not_found` or `form:field_missing`.

If a posting is received by the form step, the same rule applies there: a dropdown option or field that cannot be found parks that posting only, with `form:option_not_found` or `form:field_missing`.

For payment, identity checks or required video interviews, stop and review the requirement yourself.

---

## 1. Handling a CAPTCHA Pause

When a job portal presents a CAPTCHA or anti-bot verification:

1. The run freezes before entering further form input and keeps the live Chrome tab open. Nothing is submitted.
2. Solve the CAPTCHA yourself in the visible Chrome window, or choose to park the application if you prefer to skip it for now.
3. Confirm in the terminal only after the site finishes verifying and shows the normal application page.
4. If the challenge stays unsolved for 15 minutes (`900 s`), the posting automatically parks (`CAPTCHA_TIMEOUT`) so the run doesn't hang indefinitely.

---

## 2. Handling Form Errors

If a browser or form error occurs during filling:

1. Read the short error code in the terminal and check `report.json` inside `output/<run_id>/`.
2. **Never blindly retry a submit** if you clicked submit right before a timeout or network drop—check your email or the portal first to confirm whether the application went through.
3. Browser errors before submit exit cleanly without raw stack traces, record the posting as `failed`, and preserve all earlier results in `report.json`.
4. Before using `run --resume`, check which form actions already occurred. Recovery after a mid-form crash still needs live verification.

---

## 3. Working With Parked Applications

A posting is **parked** whenever the app needs human input before moving forward—for example, a document-gate warning, a missing legal answer (such as country work authorization), an unsolved CAPTCHA, or a blocked page.

- A parked application is **never** submitted automatically.
- At the end of a `run` (and during `run --resume`), the built-in `resolve` step lists parked postings from the current and previous runs.
- From that prompt, you can pick which postings to supply answers for and finish, leave others parked for later, or close one permanently (`x<n>`).
- `auto` does not show that list: it reopens, once per session, the parked postings that wait only for an answer, and closes none. The web page's **Put aside** list shows them and can offer one again.
- Choosing to finish a `NOT_SUBMITTED` posting first asks whether you already submitted it; yes records it `applied`.

---

## 4. Pausing With `Ctrl-C` and Resuming (`run --resume`)

`start` does not save a resumable checkpoint. Keep that invocation open while completing a CAPTCHA. If you close or interrupt it, rerun `start` with the PDF, not `run --resume`.

For the separate `run` command, only resume a known checkpoint. A stored board is restored from the saved query; use a fresh run to change boards. The same stop before submission applies to resumed runs. Check which files and fields the site may have already received.

```bash
# Resume the most recent unfinished run
.venv/bin/python -m job_automation run --resume

# Or resume a specific run by ID
.venv/bin/python -m job_automation run --resume run-20261212T192839222395Z
```

What to expect:
- **Checkpoint recovery:** Completed stages can be restored from `<app_data_root>/run-state.db`. A step interrupted before its checkpoint may need to run again.
- **Single-run lock:** Only one `run` or `run --resume` can execute at a time (`run:locked`).
- **Indeed-era runs:** a run started before the Indeed search was removed (its saved query names no Greenhouse board) cannot be resumed. `run --resume` stops with `run:indeed_removed` (exit 2) before any search or model call; start a fresh run.
- **Tamper check:** If a tailored PDF or text file was edited on disk after it was recorded, resume fails that posting (`artifact_mismatch`) instead of uploading an unverified file.
- **Common status codes:**
  - `run:no_unfinished` — no pending checkpoint is waiting to resume.
  - `run:resume_incompatible` — the saved checkpoint came from an older graph version; start a fresh `run`.
- **Clean reset note:** `.venv/bin/python -m job_automation reset --yes` archives `application.db` only. If you also want to wipe unfinished checkpoints, delete `<app_data_root>/run-state.db` (plus `-wal` and `-shm`). Deleting `run-state.db` never touches recorded outcomes in `application.db`.

---

## 5. Inspecting Traces & the Local Database Safely

### Checking LLM Calls
To see recent model calls, prompt versions, token counts, latency, and error codes without exposing any personal data:

```bash
.venv/bin/python -m job_automation traces 25
```

### Reading the Run Diary
Every `load` and `run` (success, park, stop or error) appends one anonymized entry to `docs/run-diary/YYYY-MM.md` in the source checkout; outside a checkout it goes to `<app_data_root>/run-diary/`. Set `JOB_AGENT_RUN_DIARY_DIR` to write it elsewhere. It is written only while tracing is on (`JOB_AGENT_TRACE`), and a failed diary write never changes a run's outcome or exit status. See [security.md](security.md#6-untrusted-content--sanitized-observability) for what it may and may not contain.

- **Run entry** (`## <date> · run <run id>` or `· load <load id>`):
  - **Did:** the command and flags; free-text values show as `<set>`.
  - **Expected:** what that command promises. For example, with `run --no-submit` every eligible posting reaches `NO_SUBMIT`.
  - **Actual:** the stop reason, last step, counts, model calls, documents written, search stats (`boards listed`, `boards failed`, `descriptions fetched`) and prompt/schema versions, followed by one table row per posting (`<board>#<hash>`, last step, status, reason).
- **Issue entry** (`### Issue <fingerprint> · <code> at <step>`): one per failure or park, with the posting, the exception class and `src/` file:line frames. A form failure also names the field (id, label, type, option count, and option texts for static lists). An LLM schema failure names the section, schema reason and completion tokens. The fingerprint is derived from code, step and source site, so the same bug in a later run shows the same fingerprint.
- **Before committing it**, run `git diff docs/run-diary` and check that no company, job title, URL, name, email, phone or city appears.
- **Promoting an issue:** when a fingerprint repeats, or one failure ends a run, add a row to [known-issues.md](known-issues.md) with *did*, *expected* and *actual* taken from the entry, keeping its anonymization.

The rules for database dumps below do not apply to the diary: it is meant to be reviewed and committed.

### Safe Read-Only SQLite Inspection
If you want to inspect `application.db` directly when debugging:

1. Always open the database in **read-only URI mode** so you cannot accidentally corrupt WAL state or mutate rows:
   ```python
   import sqlite3
   con = sqlite3.connect("file:/path/to/application.db?mode=ro", uri=True)
   ```
   Or from the shell: `sqlite3 -readonly ~/.local/share/job-automation/application.db`.
2. If you export a dump for debugging, write it to a private directory **outside** the Git repository (never inside the project checkout, and never commit it).
3. Treat any database dump as private personal data and delete it as soon as you finish debugging.
