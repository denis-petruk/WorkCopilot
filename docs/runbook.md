# Runbook

> **Scope / Area:** Operator procedures for the terminal workflow: pauses, errors, parked applications, and a safe read-only database dump
> **Owner:** `app maintainer`
> **Current Links:** [project-status.md](./project-status.md) · [known-issues.md](./known-issues.md) · [security.md](./security.md) · [persistence.md](./persistence.md)

Procedures below describe what the owner does by hand. The automated handling of some of these cases is planned and is not implemented yet (see the blocker policy in the known-issues list).

## Operator checks

Current state of the operator checks run through `run` (updated after Live Run 3, 2026-12-15; see [project-status.md](./project-status.md) and [known-issues.md](./known-issues.md)):

- **Run 1–2:** No-form run completed; form-on run and Greenhouse check hit Run-2 errors (`R2-F7`–`R2-F9`, `R2-F11`–`R2-F17`, fixed in `fix-r2` and Stages 33–36).
- **Run 3 (Stages 33–36):** `MODEL_FORM` preflight (`R2-F12`), zero-secret traces (`R2-F7`), clean form exit (`R2-F8`), and `site=<kind>` printing (`R2-F18`) passed. Blocked by intake budget clamp (`R3-F1`), planned-skill promotion (`R3-F9`), `grnh.se` missed in `SITE_SUFFIXES` (`R3-F12`), `1.2 years` `hard_years` skips (`R3-F20`), tailoring/PDF defects (`R3-F14`, `R3-F15`, `R3-F22`), and an external ATS cookie banner + `"Save"` loop (`R3-F18`, `R3-F19`).
- **Still pending live verification:** Greenhouse full form fill (`S35-05`) and multi-step login / MCP mail (`S36-06`) after Stages 37–41 resolve the Run-3 blockers.

Precondition: `MODEL_FORM` must be configured before any form-on run.

## 1. CAPTCHA pause

1. The run stops before any form input when a CAPTCHA is shown. Nothing is submitted.
2. The owner solves the CAPTCHA by hand in the browser session, or leaves the application parked (section 3).
3. The owner resumes only after the page is back in its expected state. The run never solves CAPTCHAs itself.

## 2. Form error

1. Read the error shown by the form or by the run output. Record the posting identifier, not the candidate's personal data.
2. Do not retry a submit that may already have been accepted. Check the posting status first.
3. If the form cannot be completed safely, park the application (section 3).
4. Browser errors before submit exit cleanly without raw tracebacks (`R2-F8` fixed in `fix-r2`, verified in Run 3); note that form-parked postings currently omit `reason`/`detail` in `report.json` (`R3-F19`).

## 3. Parked application

1. Mark the application as parked with a short reason, such as "CAPTCHA not solved" or "form error".
2. A parked application is never submitted automatically. It stays parked until the owner decides on it.
3. Review parked applications before starting a new run for the same posting.
4. Parking applies to the documents gate, form fill, and resolve steps (`R2-F8` fixed; form park reason reporting tracked under `R3-F19`).

## 3a. Resuming an interrupted run

1. `run --resume` continues the latest unfinished run (`run --resume <run_id>` a specific one) from its checkpoint with no new search, extraction or writer calls. Only one run or resume is active at a time (`run:locked`).
2. `run:no_unfinished` means nothing is waiting; `run:resume_incompatible` means the checkpoint is from another version: start a normal `run`.
3. A document changed on disk after it was recorded fails that posting (`artifact_mismatch`); it is never uploaded.
4. Deleting `<app_data_root>/run-state.db` (`-wal`, `-shm`) only loses resumability; outcomes in `application.db` stay. Note that `python -m job_automation reset --yes` archives `application.db` only; remove `run-state.db*` as well for a completely clean restart.

## 4. Safe read-only database dump

Use this to inspect the local database without changing it.

1. Open the database read-only. The connection must use the read-only mode: `sqlite3.connect("file:<db-path>?mode=ro", uri=True)`.
2. Write the dump to an output path outside the repo, for example a folder in the home directory that is not under the repository root.
3. Never write the dump into the repository. Dumps are never committed.
4. Treat the dump as private: it can contain personal data. Delete it when the inspection is done.
