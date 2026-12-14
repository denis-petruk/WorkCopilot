# Runbook

> **Scope / Area:** Operator procedures for the terminal workflow: pauses, errors, parked applications, and a safe read-only database dump
> **Owner:** `app maintainer`
> **Current Links:** [security.md](./security.md) · [persistence.md](./persistence.md)

Procedures below describe what the owner does by hand. The automated handling of some of these cases is planned and is not implemented yet (see the blocker policy in the known-issues list).

## Operator checks

Current state of the operator checks run through `run`:

- No-form run: done.
- Form-on run: hit the form errors listed in [known-issues.md](known-issues.md) (R2-F7 to R2-F9).
- Greenhouse form check: hit the form errors listed in [known-issues.md](known-issues.md) (R2-F11 to R2-F17).
- Still pending: a form-on run that succeeds, and automatic site login.

Precondition: `MODEL_FORM` must be configured before any form-on run.

## 1. CAPTCHA pause

1. The run stops before any form input when a CAPTCHA is shown. Nothing is submitted.
2. The owner solves the CAPTCHA by hand in the browser session, or leaves the application parked (section 3).
3. The owner resumes only after the page is back in its expected state. The run never solves CAPTCHAs itself.

## 2. Form error

1. Read the error shown by the form or by the run output. Record the posting identifier, not the candidate's personal data.
2. Do not retry a submit that may already have been accepted. Check the posting status first.
3. If the form cannot be completed safely, park the application (section 3).
4. A browser error before submit is not recorded as a parked application (R2-F8). See [known-issues.md](known-issues.md).

## 3. Parked application

1. Mark the application as parked with a short reason, such as "CAPTCHA not solved" or "form error".
2. A parked application is never submitted automatically. It stays parked until the owner decides on it.
3. Review parked applications before starting a new run for the same posting.
4. Parking applies to the documents gate and resolve steps. A browser error before submit is not recorded (R2-F8); see [known-issues.md](known-issues.md).

## 3a. Resuming an interrupted run

1. `run --resume` continues the latest unfinished run (`run --resume <run_id>` a specific one) from its checkpoint with no new search, extraction or writer calls. Only one run or resume is active at a time (`run:locked`).
2. `run:no_unfinished` means nothing is waiting; `run:resume_incompatible` means the checkpoint is from another version: start a normal `run`.
3. A document changed on disk after it was recorded fails that posting (`artifact_mismatch`); it is never uploaded.
4. Deleting `<app_data_root>/run-state.db` only loses resumability; outcomes in `application.db` stay.

## 4. Safe read-only database dump

Use this to inspect the local database without changing it.

1. Open the database read-only. The connection must use the read-only mode: `sqlite3.connect("file:<db-path>?mode=ro", uri=True)`.
2. Write the dump to an output path outside the repo, for example a folder in the home directory that is not under the repository root.
3. Never write the dump into the repository. Dumps are never committed.
4. Treat the dump as private: it can contain personal data. Delete it when the inspection is done.
