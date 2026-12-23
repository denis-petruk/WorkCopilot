# The cleanup, measured

I wanted a third of the Python code and tests, with every feature kept. I got simpler code, a quarter fewer test lines and very little less app code. This page has the numbers, how I checked them and what I did not check. "Before" is commit `3fb3b17`. It describes the cleanup of 2026-12-22; the app has been cut much further [since](../CHANGELOG.md).

## What changed

| Python only | Before | After |
|---|---|---|
| App lines | 35,690 | 34,248 |
| Test lines | 19,728 | 14,953 |
| App functions too tangled to follow (complexity over 20) | 87 | 0 |
| Worst function in the app | 82 | 20 |
| App functions longer than 60 lines | 47 | 0 |
| Lint and type rules switched off in the app | 25 | 15 |
| Lint and type rules switched off in tests | 76 | 48 |
| Repeated blocks of six lines or more in the app | 2 | 1 |

Complexity counts the paths through a function. The longest function was 375 lines.

## Why the app did not shrink to a third

There was little copy-paste to remove. Most of the app is rules: what counts as personal data, which jobs fit, which questions only a person may answer. Splitting an oversized function also adds lines, because each part needs a name and a signature. Cutting further would have meant dropping rules or squeezing lines together, and neither makes the code cleaner.

What did go was code nothing used: the old search and saved-preferences code, a hidden browser for job pages outside Greenhouse, Windows file locks (the app runs in WSL there), hand-copied region tables and several layers that only passed data along.

## Does it still do the same things

- **The tests from before the cleanup** run against the new code: 1,568 passed. One failed, and it always fails in this container because it runs as root. They could not run against removed code, so for this check I put the hidden browser back in a throwaway copy, and changed two private names that three tests use. Four files test removed code and cannot load. I compared those by hand with the new tests.
- **The new tests** pass: 1,500, with that same one failure.
- **The web page** looks the same: three screenshots from before and after are identical, byte for byte.
- **Offline evaluations** pass: no identifier in 86 model requests, no forbidden action in six forms and 52 of 52 eligibility decisions right.
- **Two reviewers who had not done the cleanup** compared old and new code. One read the privacy, form, Submit and resume code and found three tiny differences, none visible to a user. The other ran about 110,000 generated cases through the matching, résumé reading and document code. It found one difference, and that one is an improvement: see the first bug below.

## Are the smaller tests as good

I planted small bugs in the code and counted how many each set of tests caught. In every area the new tests catch as many as the old ones. Both miss some: in the final counts, 47 of 100 in document writing and 18 of 40 in forms. That gap was there before. Many planted bugs change nothing a user would see, but not all, so better tests there are worth more than fewer lines.

The bugs both sets missed included two that matter: applying to a job twice when the page already shows it was sent, and applying to one that was sent from somewhere else during the run. The app handled both correctly, and now a test fails if that breaks.

## Are the architecture rules still enforced

Yes, by tests that fail the build:

- Each part's core rules know nothing about the browser, the database or the model.
- Only `entrypoints/` connects the parts.
- LangGraph stays in the files listed in [architecture](architecture.md).
- No file uses another file's private names.
- No model gets a tool that submits.

The architecture tests went from 21 small ones to 5 larger ones. A reviewer planted 173 violations of the layer and library rules, and all were caught.

## Bugs found on the way, now fixed

- A random internal id could look like a phone number, so the privacy guard blanked part of it in form requests. Its digits also counted as facts, so an invented number such as "12 services" could pass the check on a résumé. The id is no longer in that text, and documents written under the old check are not reused.
- An invisible null character in a text résumé could crash the upload, or hide a phone number from the first privacy check. It is removed first.

## Not checked

- No run with the live model since the cleanup. *Live check pending.*
- No real mailbox. The sign-in and mail code was compared by reading and offline tests only.
