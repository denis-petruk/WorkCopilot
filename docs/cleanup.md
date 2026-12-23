# The cleanup, measured

I wanted a third of the code. The first pass kept every feature and saved almost nothing: there was little copy-paste, because most of the app was rules. So on the second pass I decided what the app does *not* need to do. That got it to 44%.

| Python only | Before (`3fb3b17`) | First pass, 2026-12-22 | Now, 2026-12-23 |
|---|---|---|---|
| App lines | 35,690 | 34,248 | **15,851** |
| Test lines | 19,728 | 14,953 | **11,761** |
| App files | 145 | 145 | 113 |
| Functions too tangled to follow (complexity over 20) | 87 | 0 | 0 |
| Worst function | 82 | 20 | 20 |
| Functions longer than 60 lines | 47 | 0 | 1 |
| Longest function, in lines | 376 | 59 | 66 |
| Lint and type rules switched off in the app | 25 | 15 | 6 |

Complexity counts the paths through a function. No line got longer to make these numbers look better: the limit is still 120 characters, and the linter enforces it.

## What went

- **Features v1 does not need:** Ollama, Groq, mail codes, site sign-in, the terminal menu and all commands but `reset`, merging a new résumé into the old one, upgrades of old profiles.
- **Old code that could click Submit.** Nothing called it any more. It should not have been there.
- **Questions during a run,** and everything that parked a job and picked it up after an answer.
- **Fallbacks.** A step that fails skips the job and says why.

## The third pass

The second pass ended at 15,539 lines. New form rules then took the app back up to 16,474. I went over it once more for code that does nothing for the user, and got to 15,851. Without blank lines, comments and docstrings that is 12,742 lines before and 12,207 after.

What went: job fields nobody reads, a second way to fetch a posting's text, four of the eight search fields, skill links nothing follows, a table of provinces that `pycountry` already has, and reading Word files, which the page never accepted.

I had hoped for 6,000. Most of what is left is rules: what to mask, what a posting asks for, what a form question means, whether a sentence is true. Getting there would mean removing features, not tidying.

## What it costs

- One job site, one model provider, no fully local mode.
- A skipped job cannot be brought back from the page.
- Unusual résumé layouts read worse. The page lists the lines it could not place.
- After a crash the current job starts again. One that may have been sent never does.

## How I know it still works

- **1,896 tests pass** on my Mac, in a fresh copy installed the way the README says.
- **Live runs** with an invented person and with my own résumé: [proof](proof.md). I repeated the invented one after the last change to the code.
- **The live evaluation** passes every mark: [latest results](../evals/results/latest.md).
- **The last untangling changed nothing:** old and new code gave identical output on the recorded answers, on the attack sets, and on thousands of random cases.
- **The rules are still tests.** The core knows nothing about the browser, the database or the model; only `entrypoints/` connects the parts; LangGraph stays in the files listed in [architecture](architecture.md); no model gets a tool that submits.

## Where shrinking hurt

Reviewers who had not done the cutting attacked the result, and found things the tests had missed:

- The smaller privacy filter let through short street forms, such as "Dr" and "Ln", that the old one caught.
- It was sure of a wrong name in 14 of 108 difficult résumés, against 5 before. Now it is 1, and an unclear header asks.
- The first small truth check let through 181 of 821 false claims. Now it is 34; the old, larger one let through 217.

## Not checked

- I did not repeat the planted-bug test on today's smaller test suite. On the first pass both the old and the new tests missed 47 of 100 planted bugs in document writing.
- A real employer's form, and the macOS and Windows launchers.
