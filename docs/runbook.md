# Runbook

How to run WorkCopilot, what to do when something stops, and how to look at its data safely.

## Start

`python -m job_automation`, or a double-click launcher in the repository root, serves a page on `127.0.0.1` and opens it. `web --port N` fixes the port and `web --no-browser` only prints the link. Each link works once: your browser stays signed in, and a link from an earlier start no longer works. Press Ctrl-C in the launcher window, or close it, to quit.

You need Google Chrome and a free key from [build.nvidia.com](https://build.nvidia.com).

1. **Key.** Paste it once. It goes into your computer's password store. Without one it lasts until you quit. A key in `.env` or the shell is used as it is.
2. **Résumé.** A PDF up to 10 MB. Code reads it on your computer and nothing is sent yet. If your name is not certain, the page asks for it.
3. **Check.** Correct your contacts, add your pronouns if you want forms filled with them, then answer two questions: are you allowed to work in your country, and will you need sponsorship there. You can open the exact lines that will be sent and tick any to keep back. Under the lines that stay, tick **send this one** if a line about your work landed there; lines with your name, contacts or identifiers, or about health, religion, family, ethnicity or a criminal record, have no tick. If you correct your name here, the lines are hidden again and shown once more before anything is sent.
4. **Find me jobs.** Now the résumé is read by the model, and the search starts.

Later starts ask nothing: press **Find me jobs**. **Change my details**, **Use another résumé** and **Change the key** are at the bottom of the page. Another country gets its own two answers.

## During a search

It searches the job titles on your résumé, in your country and remote. **Look for something else** takes a title or a place instead. `CA` means the whole country; `Toronto, ON, CA` means that city.

Each job stops twice, and never for anything else:

1. **Happy with these?** Read the résumé and the letter. Use both, try one again (three times at most), or skip the job for good.
2. **Over to you.** The form is filled in. Fill in whatever the page lists as still empty, pass a human check if there is one, read every field and press Submit in Chrome. The page notices the confirmation. If it does not, press **I sent it, but nothing happened here**.

**A form can send what is typed, and your files, to the employer before you press Submit.** Only search where you mean to apply.

**Stop here** works at any time. It ends when nothing is left, or at today's limit (`JOB_AGENT_DAILY_APPLICATION_CAP`, 10 sent applications by default).

## When a job is skipped

The page says why in a sentence. A skipped job is recorded, so you see it once.

| Why | What happens |
| --- | --- |
| You have not answered the two questions for its country | Skipped before anything is sent. It can come back once you answer |
| The documents failed their check twice, or do not fit the page | Skipped |
| The site wants an account, or a human check before it shows the form | Skipped. The app never solves or avoids a check |
| It was at Submit and nobody knows whether it went | Never offered again, and neither is a repost of it. Look for the employer's email |
| You said you did not send it | Not offered again |
| The posting could not be read | Tried again in a later search |

## When something fails

- **NVIDIA or a job board is busy.** Each request is retried once, after the wait the service asks for. Then the search pauses five minutes once. If that does not help it ends, and no job is lost.
- **"NVIDIA didn't answer"** while a résumé is read: try again in a few minutes. Your upload is still there.
- **"The AI's answers about your résumé didn't make sense twice in a row"**: try again. Nothing was saved.
- **"Already running"**: another window is searching. Only one search runs at a time.
- **The app crashed.** Start it again. The job it was on starts over, unless it was already at Submit.
- **It asks for your résumé again.** Your profile was made by an older version. Your answers and contacts stay where they can.

A new résumé replaces everything that was read from the old one. Contacts you typed and your answers stay. The uploaded file itself is not kept.

`python -m job_automation reset` archives the database and starts an empty one. It asks first; `--yes` skips the question.

## Settings

All are optional and listed in [.env.example](../.env.example). For experiments set two:

- `JOB_AGENT_APP_DATA_ROOT`: a folder outside the checkout. Without it a run uses your real profile and history.
- `JOB_AGENT_RUN_DIARY_DIR`: where the run diary goes.

`JOB_AGENT_GREENHOUSE_BOARDS` searches one to five boards instead of the shipped list. For a path like `/exampleco/jobs/123` the board is `exampleco`.

## Traces and the run diary

Each model call and each step of the graph leaves one JSON line in `<app_data_root>/traces/YYYY-MM-DD.jsonl`: ids, model, versions, counts, seconds and a code. There is no text from you or the posting.

Every upload and every round of a search adds one anonymized entry to `<app_data_root>/run-diary/YYYY-MM.md`. It is on while `JOB_AGENT_TRACE` is on, and a failed write never changes a run. An entry holds stop reasons, counts, versions and one row per posting, named by a short hash. Each failure is an issue with its code, step and source line; a form failure also names the field, never what was typed. [Security](security.md#6-untrusted-content--sanitized-observability) says what it may contain.

Before copying anything into the repository, check that no company, title, URL, name, email, phone or city comes with it. When the same issue repeats, add a row to [known issues](known-issues.md).

## Looking at the database

Open it read-only, so you cannot change anything:

```bash
sqlite3 -readonly ~/.local/share/job-automation/application.db
```

A dump is personal data. Keep it outside the repository and delete it when you are done.
