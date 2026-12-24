# Runbook

How to run WorkCopilot, what to do when something stops, and how to look at its data safely.

## Start

`./start-workcopilot.sh` serves a page on `127.0.0.1` and opens it. It is the only way in: `Start WorkCopilot.command` and `Start WorkCopilot.bat` are the same script for a double click. `--port N` fixes the port and `--no-browser` only prints the link. Each link works once: your browser stays signed in, and a link from an earlier start no longer works. Press Ctrl-C in the launcher window, or close it, to quit.

You need Google Chrome and a free key from [build.nvidia.com](https://build.nvidia.com).

1. **Key.** Paste it once. It goes into your computer's password store. Without one it lasts until you quit. A key in `.env` or the shell is used as it is.
2. **Résumé.** A PDF, Word (.docx), TXT or MD file up to 10 MB. Code reads it on your computer and nothing is sent yet. Your name has to come out before anything is sent, and the page asks for it only when code finds none in the file.
3. **Check.** Look at your name first: it is taken out of the lines that are sent. Fill in your city and country and correct your contacts. Citizenship is optional. The app assumes that you may work in the country you live in without a sponsor. If that is wrong, say "Requires sponsorship" in the résumé. You can open the exact lines that will be sent and tick any to keep back. Under the lines that stay, tick **send this one** if a line about your work landed there; lines with your name, contacts or identifiers, or about health, religion, family, ethnicity or a criminal record, have no tick. If you correct your name here, the lines are hidden again and shown once more before anything is sent.
4. **Find me jobs.** Now the résumé is read by the model, and the search starts.

Later starts ask nothing: press **Find me jobs**. **Change my details**, **Use another résumé** and **Change the key** are at the bottom of the page.

## During a search

It searches the job titles on your résumé, in your country and remote. **Look for something else** takes a title or a place instead. `CA` means the whole country; `Toronto, ON, CA` means that city.

Each job stops twice, and never for anything else. The form is filled in a Chrome without a window, so nothing comes to the front until stop two.

1. **Happy with these?** Read the résumé and the letter. Use both, or skip the job for good.
2. **Over to you.** Chrome opens with the form filled in. Check the answers the page lists, complete any it left for you, pass a human check if there is one, read every field and press Submit in Chrome. The page notices the confirmation. If it does not, press **I sent it, but nothing happened here**.

**What it does without you** has two switches. You can change them during a search, and both are off at every start.

- **Use the résumé and letter without showing me** leaves out stop one.
- **Press Submit for me** leaves out stop two. It presses once and waits up to 20 seconds for the site to confirm. It stops for you when a field is empty, an answer is only assumed, the site checks for humans or did not confirm. In the last case the form may already be sent, so look for the employer's email before you press Submit again.

**Save what you want to keep.** The résumés and letters are deleted when the search ends, also when you stop it. Use **Open the PDF** at stop one.

**A form can send what is typed, and your files, to the employer before you press Submit.** Only search where you mean to apply.

**Stop here** works at any time. It ends when nothing is left, or at today's limit (`JOB_AGENT_DAILY_APPLICATION_CAP`, 10 sent applications by default).

## When a job is skipped

The page says why in a sentence. A skipped job is recorded, so you see it once.

| Why | What happens |
| --- | --- |
| It is in a country where you may not work | Skipped before anything is sent |
| The documents failed their check twice, or do not fit the page | Skipped |
| The site wants an account, or a human check before it shows the form | Skipped. The app never solves or avoids a check |
| It was at Submit and nobody knows whether it went | Never offered again, and neither is a repost of it. Look for the employer's email |
| You said you did not send it | Not offered again |
| The posting could not be read | Tried again in a later search |

## The limit of the free key

The app runs on a free NVIDIA key, and that key has a request limit. This is a limit of the free option, not a fault in the app, and no setting removes it.

- **How it shows:** NVIDIA answers "too many requests" (HTTP 429). The app waits at least 15 seconds and asks once more. If NVIDIA is still busy, the search pauses once for five minutes, and then it ends. No job is lost.
- **What I saw:** on 2026-12-23 the refusals began after about 150 requests in a row. After that, a pause of ten minutes was enough for only about ten more forms. These are my own observations. I did not find out how NVIDIA counts.
- **What it costs:** without refusals, a form takes about 13 seconds of model time. While NVIDIA was refusing, one form in ten took more than 34 seconds.
- **What it is not:** the limit is not why the first real run was slow. That search had no refusal while it read postings. A posting took 17 seconds instead of 5, because the short version asks the model for more text about each one. The first documents came after 190 seconds instead of about 50.
- **What I changed:** the app now reads eight postings at once, not three. After 30 seconds it stops reading as soon as one posting fits, and writes the documents for the best one so far. In three whole searches for an invented person the first documents came 38, 51 and 66 seconds after the first posting. The 66 was with a limit of 35 seconds. When nothing fits for a while, it takes longer.
- **What uses it up:** each posting, each pair of documents and each form costs at least one request. Everything that uses the same key shares the limit, also tests and a second copy of the app.
- **What helps:** run one thing at a time, and search again later.

## When something fails

- **NVIDIA or a job board is busy.** With NVIDIA it is mostly [the limit of the free key](#the-limit-of-the-free-key). Each request is retried once, after the wait the service asks for. Then the search pauses five minutes once. If that does not help it ends, and no job is lost.
- **"NVIDIA didn't answer"** while a résumé is read: try again in a few minutes. Your upload is still there.
- **"Already running"**: another window is searching. Only one search runs at a time.
- **The app crashed.** Start it again. The job it was on starts over, unless it was already at Submit.
- **It asks for your résumé again.** Your profile was made by an older version. Your answers and contacts stay where they can.

A new résumé replaces everything that was read from the old one. Contacts you typed and your answers stay. The uploaded file itself is not kept.

## Settings

All are optional and listed in [.env.example](../.env.example). For experiments set `JOB_AGENT_APP_DATA_ROOT` to a folder outside the checkout. Without it a run uses your real profile and history.

`JOB_AGENT_GREENHOUSE_BOARDS` searches the boards you name instead of the shipped list. For a path like `/exampleco/jobs/123` the board is `exampleco`.

## Traces

Each model call and each step of the graph leaves one JSON line in `<app_data_root>/traces/YYYY-MM-DD.jsonl`: ids, model, versions, counts, seconds and a code. There is no text from you or the posting.

Before copying anything into the repository, check that no company, title, URL, name, email, phone or city comes with it. When the same issue repeats, add a row to [known issues](known-issues.md).

## Looking at the database

Open it read-only, so you cannot change anything:

```bash
sqlite3 -readonly ~/.local/share/job-automation/application.db
```

A dump is personal data. Keep it outside the repository and delete it when you are done.
