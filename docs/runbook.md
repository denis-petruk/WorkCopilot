# User & Troubleshooting Runbook

This is the practical day-to-day guide for running WorkCopilot locally—how to prepare your environment, what to do when a run pauses, how to start again safely, and how to inspect your local SQLite database without touching live data.

---

## The browser page

`python -m job_automation` (the same as `web`, or a double-click launcher in the repository root) serves a page on `127.0.0.1` and opens it. `--port` fixes the port; `--no-browser` only prints the link.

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

1. **NVIDIA Build (the only provider):** set `NVIDIA_API_KEY` in `.env` (or shell exports). Default model: `nvidia/nemotron-3.5-lightning-30b-a3b` (`NVIDIA_MODEL`). Résumés and letters use `nvidia/nemotron-3.5-super-vl-120b-a12b` (`NVIDIA_WRITER_MODEL`); reading postings can be moved with `NVIDIA_EXTRACT_MODEL`. An empty value, or a model that answers 403, 404 or 5xx, means `NVIDIA_MODEL` is used. The optional call settings are `LLM_NUM_CTX`, `LLM_TIMEOUT_S`, `LLM_MAX_TOKENS` and `LLM_TEMPERATURE`; the older `OLLAMA_*` names are ignored.
2. **Google Chrome installed:** Browser form filling drives your locally installed Chrome via Patchright with a private persistent browser profile.
3. **Isolate testing when experimenting:** Set `JOB_AGENT_APP_DATA_ROOT` to a dedicated directory outside the checkout if you want to keep test data separate from your main profile.

### One command: `auto`

```bash
.venv/bin/python -m job_automation load /path/to/resume.pdf   # once, or after the résumé changes
.venv/bin/python -m job_automation auto
.venv/bin/python -m job_automation auto --watch 60            # search again every 60 minutes
```

`auto` searches, scores, writes the documents, fills the form and goes on to the next posting until nothing is left.

It stops for four things only:

1. **Each résumé and cover letter:** `a` approve, `r` or `l` rewrite one, `s` skip the job for good, `q` stop the run. A line that could not be checked against your profile is left out, and the review says so. For a job where no written line passed, your own lines are used and the review says that too. If the letter still fails after one rewrite, or a PDF cannot be made, the job is skipped, the run says why and goes on.
2. **Questions only you can answer:** work authorization and sponsorship for the search country (asked before scoring; yes or no), and required form fields the profile cannot fill (asked after the round's postings; the form is then filled again). Press Enter to leave one blank; it is not asked again in that run and nothing is assumed.
3. **A CAPTCHA:** solve it in the open Chrome window, then confirm in the terminal.
4. **Submit:** you click it in Chrome, then press Enter. The posting is recorded as `applied` (`OWNER_SUBMITTED`) only when a confirmation page appears or you say you submitted; if you answer that you did not, it is kept aside (`NOT_SUBMITTED`). A posting handed to you is marked before you can click (`SUBMIT_UNCONFIRMED`), and no later error or crash changes that into something retried. No code path clicks Submit.

Stopping is not an answer. If you stop or the run fails at the Submit step, the next `auto` asks "Did you submit your application for X at Y?": yes records it `applied`, no offers the form again, Enter leaves it. A run stopped at a CAPTCHA offers that job again.

A job that matches an earlier application (same company, title and location, near-identical description; "Inc." or "(Remote)" make no difference) under a new posting id is not reviewed or filled until you answer "Apply again?" with yes. It is checked at the review and again before the form, so twins and reopened postings are caught too. The database keeps a small fingerprint of each application for this, so deleting run folders does not lose it.

It ends when nothing is left, at today's limit (`JOB_AGENT_DAILY_APPLICATION_CAP`, default 10 submitted applications), after three rounds that settle nothing, when you quit a review, or on `Ctrl-C`. When the model service or every job board is rate limiting or down, each model request is retried once, after the `Retry-After` it sends (up to 120 seconds) or 15 seconds; then the run pauses 5, 15 and 30 minutes before giving up. Nothing is counted against a posting during an outage. Boards that could not be read are counted in the round's summary.

- **Search terms:** `--title` and `--location`, else `JOB_AGENT_RUN_TITLE` / `JOB_AGENT_RUN_LOCATION`, else the profile. Titles come from the profile with 0 model calls: role families from your position titles and skill clusters, your own titles, and none more senior than your experience supports. A search location is never evidence of work authorization.
- **Sources:** by default the shipped catalog of public Greenhouse boards, stored in the app database on first use. Each round reads it again. Boards are listed without job descriptions. `JOB_AGENT_GREENHOUSE_CONCURRENCY` (1–32, default 8) caps parallel board requests; `JOB_AGENT_GREENHOUSE_BOARDS` or `--greenhouse-board` replaces the catalog with 1–5 public board slugs for debugging. The Indeed search was removed.
- **Eligibility:** on `load`, when the résumé address names a recognizable country, that country is offered as a suggestion. It answers nothing until you choose yes or no yourself, on the web profile page or when `auto` asks.
- **One run at a time:** `auto` holds the run lock across rounds. It keeps no checkpoint; run it again and settled postings are not offered twice.

### Loading a résumé in the terminal

The page does this for you. Without the page, run `load`:

```bash
.venv/bin/python -m job_automation load /path/to/resume.pdf
```

`load` lists the lines it keeps back and the lines it will send; type the numbers of any that are personal, `+` and a number to release a kept line (the lists are then shown again), press Enter to send, or `q` to stop. If it stops with `candidate:owner_name_required`, nothing was sent: give the name as the résumé writes it (`--name "Full Name"`). Read the profile summary it prints. Then open the page to correct and confirm your details; its `Missing:` line lists what a form may ask for. If `auto` stops with `candidate:resume_review_required`, the profile was made before lines were checked: load the résumé again.

Loading a changed résumé replaces what was read from the old one (work history, projects, skills, education, credentials, languages, links and summary), including any change made to those entries. Your answers stay, and so does every contact detail you typed or confirmed; the new résumé only fills the empty ones, so check them on the profile page. Confirm the profile again before a run. Loading the same file and sending the same lines changes nothing. A profile saved in an older format is not read (`candidate:resume_upload_required`): load the résumé again.

`.venv/bin/python -m job_automation reset` archives `application.db` and starts an empty one.

### Choosing where to search

- `--greenhouse-board TOKEN` on `auto` (debugging) searches these public boards instead of the catalog. For a path like `/exampleco/jobs/123` the token is `exampleco`: a board slug, not an API key, full URL or job ID. Pass up to five slugs joined by commas without spaces.
- `RUN_FORM_SITES=greenhouse` filters application destinations; it does not select the source.
- `--location CA` searches the whole country: onsite and hybrid places in it, remote open to it, and region-wide remote ("Remote - North America", "Americas", "Anywhere"), where the job description decides the country. Remote limited to another country is rejected. `--location "Toronto, ON, CA"` keeps only postings whose location names that city, in any work mode, unless the location puts it elsewhere ("London, UK"). A bare city name counts only for large Canadian cities.
- Leave `--title` out to search from the profile, or pass a phrase present in the listing. A posting whose link points to the employer's own site opens Greenhouse's embedded form for the same job. Applied, parked and skipped postings are removed before the batch of 20 is cut, so each run sees new ones.
- If a board has no matches, check the title, location and link format. A failed board request is not the same as a successful search with no eligible jobs. Stop on access denial or a rate limit.

A form may store field values or upload files **before** the final Submit click. Only use a board where you have permission to apply.

The app has no accounts: a page that asks for a sign-in is left untouched and the posting is skipped (`ACCOUNT_REQUIRED`). For payment, identity checks or required video interviews, stop and review the requirement yourself.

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

1. Read what the page or terminal says and check `report.json` inside `output/<run_id>/`.
2. **Never blindly retry a submit** if you clicked submit right before a timeout or network drop—check your email or the portal first to confirm whether the application went through.
3. Browser errors before submit exit cleanly without raw stack traces, record the posting as `failed`, and preserve all earlier results in `report.json`.
4. Before trying a posting again, check which fields and files the site may already have received. Recovery after a mid-form crash still needs live verification.

---

## 3. Working With Parked Applications

A posting is **parked** whenever the app needs human input before moving forward—for example, a document-gate warning, a missing legal answer (such as country work authorization), an unsolved CAPTCHA, or a blocked page.

- A parked application is **never** submitted automatically.
- `auto` reopens, once per session, the parked postings that wait only for an answer, and closes none.
- The web page's **Put aside** list shows the rest and can offer one again.

---

## 4. Stopping and Starting Again

`Ctrl-C`, or **Stop** on the page, ends the run. No run state is saved between sessions: start again, and postings already recorded (applied, skipped, parked) are not offered twice. If you stopped at the Submit step, you are asked whether you submitted it. Only one run can be active at a time.

---

## 5. Inspecting Traces & the Local Database Safely

### Checking LLM Calls
Each model call leaves one JSON line in `<app_data_root>/traces/YYYY-MM-DD.jsonl`: ids, model, prompt version, token counts, latency and the error type, with no text from you or the posting.

### Reading the Run Diary
Every `load` and every search round of `auto` or the page (success, park, stop or error) appends one anonymized entry to `<app_data_root>/run-diary/YYYY-MM.md`. It stays on your computer and is not part of the repository. Set `JOB_AGENT_RUN_DIARY_DIR` to write it elsewhere. It is written only while tracing is on (`JOB_AGENT_TRACE`), and a failed diary write never changes a run's outcome or exit status. See [security.md](security.md#6-untrusted-content--sanitized-observability) for what it may and may not contain.

- **Run entry** (`## <date> · auto · run <run id>` or `· load <load id>`):
  - **Did:** the command, such as `auto` or `load`.
  - **Expected:** what that command promises.
  - **Actual:** the stop reason, last step, counts, model calls, documents written, search stats (`boards listed`, `boards failed`, `descriptions fetched`) and prompt/schema versions, followed by one table row per posting (`<board>#<hash>`, last step, status, reason).
- **Issue entry** (`### Issue <fingerprint> · <code> at <step>`): one per failure or park, with the posting, the exception class and `src/` file:line frames. A form failure also names the field (id, label, type, option count, and option texts for static lists). An LLM schema failure names the section, schema reason and completion tokens. The fingerprint is derived from code, step and source site, so the same bug in a later run shows the same fingerprint.
- **Before copying anything from it into the repository**, check that no company, job title, URL, name, email, phone or city comes with it.
- **Promoting an issue:** when a fingerprint repeats, or one failure ends a run, add a row to [known-issues.md](known-issues.md) with *did*, *expected* and *actual* taken from the entry, keeping its anonymization.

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
