# User & Troubleshooting Runbook

This is the practical day-to-day guide for running `job_automation` locally—how to prepare your environment, what to do when a run pauses, how to resume safely, and how to inspect your local SQLite database without touching live data.

---

## Before You Start (Preflight Checklist)

1. **Ollama running locally:** Make sure Ollama is started and the models listed in `.env` (`MODEL_EXTRACT`, `MODEL_WRITER`, `MODEL_FORM`) are pulled.
2. **`MODEL_FORM` set for form runs:** Any `run` with forms enabled (including `run --resume`) checks `MODEL_FORM` up front and exits with code `2` (`config:model_form_unset`) if it is empty. Runs with `--no-form` do not require it.
3. **Google Chrome installed:** Browser form filling drives your locally installed Chrome via Patchright with a private persistent browser profile.
4. **Safe dry-run flag:** When testing a new search or ATS portal, pass `--no-submit` so the run fills forms and stops cleanly right before submission with zero submit clicks:
   ```bash
   .venv/bin/python -m job_automation run \
     --title "Backend Developer" \
     --location "Toronto, ON, CA" \
     --form-site greenhouse \
     --no-submit
   ```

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
4. Running `run --resume` retries a `failed` posting cleanly (up to 3 retries before parking as `RETRY_LIMIT`) without re-registering an already-created site account.

---

## 3. Working With Parked Applications

A posting is **parked** whenever the app needs human input before moving forward—for example, a document-gate warning, a missing legal answer (such as country work authorization), an unsolved CAPTCHA, or a blocked page.

- A parked application is **never** submitted automatically.
- At the end of a `run` (and during `run --resume`), the built-in `resolve` step lists parked postings from the current and previous runs.
- From that prompt, you can pick which postings to supply answers for and finish, leave others parked for later, or close one permanently (`x<n>`).

---

## 4. Pausing With `Ctrl-C` and Resuming (`run --resume`)

You can safely stop a run mid-flight (for example, at a document review or form pause) and continue later:

```bash
# Resume the most recent unfinished run
.venv/bin/python -m job_automation run --resume

# Or resume a specific run by ID
.venv/bin/python -m job_automation run --resume run-20261212T192839222395Z
```

What to expect:
- **Zero repeated work:** Completed search, extraction, and tailoring steps are restored from `<app_data_root>/run-state.db` with zero extra LLM calls.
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
