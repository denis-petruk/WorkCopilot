# User & Troubleshooting Runbook

This is the practical day-to-day guide for running `job_automation` locally—how to prepare your environment, what to do when a run pauses, how to resume safely, and how to inspect your local SQLite database without touching live data.

---

## Before You Start (Preflight Checklist)

1. **NVIDIA trial is synthetic only.** `nvidia-check` accepts no document input. Set `NVIDIA_API_KEY` privately, never print it, and only run the check if you intend to use provider credits. `nvidia-check --help` is offline. A live synthetic probe needs the optional NVIDIA client; the current environment and checked-in lock do not yet include it. The active checkout still exposes `--after-local`, a legacy flag superseded by the NVIDIA-only decision. Do not use it to test the new design.
2. **Private data stays out of the trial.** Real-data model commands require a separately verified NVIDIA deployment, applicable data-use terms, and an enforced guard. A key, redaction, or `--no-form` does not unlock a real résumé route. See [model data policy](security.md#2-hard-pii-and-model-data).
3. **Google Chrome installed:** Browser form filling drives your locally installed Chrome via Patchright with a private persistent browser profile.
4. **Isolate testing:** Start with synthetic data in a fresh local data directory. Set `JOB_AGENT_APP_DATA_ROOT` to a dedicated directory outside the checkout for the entire session. Do not overwrite an existing profile or resume an unrelated checkpoint.

### One-command application

**Workflow target:** These examples document the model-dependent route after a verified endpoint is wired. The catalog probe does not enable `start`, `load`, or a live `run`.

```bash
.venv/bin/python -m job_automation start /path/to/resume.pdf
```

Use this only when you intend to interact with an external site. A live form can store answers or receive files before submission. For a document-only check, use the separate `load` and `run --no-form` commands below.

- **Search terms:** `JOB_AGENT_RUN_TITLE` takes precedence. Otherwise use the most recent position without leading seniority, falling back to no title filter. `JOB_AGENT_RUN_LOCATION` takes precedence over the profile country. The fallback is `CA` for remote search. A search location is never evidence of work authorization.
- **Sources:** `JOB_AGENT_GREENHOUSE_BOARDS` can override the default list with 1–5 comma-separated public board slugs, with no spaces. The default is `affirm,tailscale,thanx`. The app prepares at most one posting from a bounded set, not the best match across every available listing. Partial coverage can produce a warning even if another board returns usable jobs.
- **Inference:** WorkCopilot's direction is NVIDIA only via LangChain. Verify the endpoint's data use and the fail-closed guard before using any candidate data. Do not use older builds or a fallback model to bypass that check.
- **Eligibility:** If work authorization or sponsorship for the chosen country is unconfirmed, only provisional drafts are possible. No form opens. Use **2. View / edit profile** to confirm both answers accurately; never infer them from the résumé. Denied or expired authorization stops the run.
- **Review:** `start` does not pause for routine document review; it still applies factual checks. This route does not sign in or register accounts. An unresolved legal answer or failed check can prevent completion. Complete any CAPTCHA yourself in the open Chrome window, then press Enter in the terminal during that same invocation. At final handoff, inspect the form and release Chrome with Enter in the terminal. The app does not click Submit.

### Check which sources are wired in

```bash
.venv/bin/python -m job_automation sources
```

This is an offline inventory, not a connectivity check. With JobSpy 1.5.0 it lists ten upstream site names, not ten working WorkCopilot providers. WorkCopilot's JobSpy adapter maps Indeed and LinkedIn; the legacy terminal search uses Indeed, and LinkedIn is not a supported application destination. The one-command `start` route uses the direct public Greenhouse API. Discovery alone does not mean a form can be filled.

### Pick a public Greenhouse board

Use the board slug from the public job page. For a path like `/exampleco/jobs/123` the token is `exampleco`. Replace `TOKEN` below with that slug, not an API key, full URL or job ID. Use 1–100 letters (ASCII), digits, underscores or hyphens per slug. To search multiple boards, pass up to five slugs joined by commas without spaces.

- `--greenhouse-board TOKEN` selects the public board or boards instead of Indeed. `--form-site greenhouse` filters application destinations; it does not select the source.
- `--location CA` matches jobs explicitly marked remote in Canada. Use `--location "Toronto, ON, CA"` for a specific city. A generic remote label without a country is not enough.
- Use a title phrase present in the listing. Only eligible Greenhouse-hosted application links tied to the selected board and job ID qualify. The direct route prepares at most one top-ranked posting per run.
- If a board has no matches, check the title, location and link format. A failed board request is not the same as a successful search with no eligible jobs. Stop on access denial or a rate limit.

### Optional: stop at the PDFs

The commands below are for verified deployments only. `--no-form` stops browser filling, not inference.

Replace the path with a synthetic résumé. Review the profile summary after `load`. If roles are missing, entries repeat, or project counts are wrong, correct the import before matching.

```bash
.venv/bin/python -m job_automation load /path/to/resume.pdf
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --no-form
```

Check the PDFs against the source profile and posting. A skipped or parked posting may not produce any documents; inspect its reason in the report.

### Form check: stop before submission

Use this model-dependent workflow only on a verified deployment.

Only use a board where you have permission to test. A form may store field values, upload files or start authentication **before** the final submit click. `--no-submit` does not prevent those actions. When in doubt, keep `--no-form`.

```bash
.venv/bin/python -m job_automation run --greenhouse-board TOKEN --title "Software Engineer" --location CA --form-site greenhouse --no-submit
```

The terminal stops before submission even if you omit `--no-submit`. Review the filled form in Chrome, then press Enter in the terminal to release the browser. Do not press Enter before you finish reviewing. Check `form_reasons` for `NO_SUBMIT` in the run report. Verify the fields too: an empty search, early cancellation or parked form is not a successful check.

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
