# The cleanup, measured

I wanted a third of the code. The first pass kept every feature and saved almost nothing: there was little copy-paste, because most of the app was rules. So on the second pass I decided what the app does *not* need to do. That got it to 44%. On the third pass I let the model decide more, and it is now 24%.

| Python only | Before (`3fb3b17`) | First pass, 2026-12-22 | Now, 2026-12-24 |
|---|---|---|---|
| App lines | 35,690 | 34,248 | **8,673** |
| Test lines | 19,728 | 14,953 | **9,962** |
| App files | 145 | 145 | 90 |
| Functions too tangled to follow (complexity over 20) | 87 | 0 | 0 |
| Worst function | 82 | 20 | 10 |
| Functions longer than 60 lines | 47 | 0 | 1 |
| Longest function, in lines | 376 | 59 | 63 |
| Lint and type rules switched off in the app | 25 | 15 | 6 |

Complexity counts the paths through a function. No line got longer to make these numbers look better: the limit is still 120 characters, and the linter enforces it.

## What went

- **Features v1 does not need:** Ollama, Groq, mail codes, site sign-in, the terminal menu and its commands, merging a new résumé into the old one, upgrades of old profiles.
- **Old code that could click Submit.** Nothing called it any more. The auto submit of today is new code, in one place and behind a switch.
- **Questions during a run,** and everything that parked a job and picked it up after an answer.
- **Fallbacks.** A step that fails skips the job and says why.

## The third pass

The second pass ended at 15,539 lines, and new form rules took the app back up to 16,474. First I removed only code that did nothing for the user. That gave 15,851 lines, and I wrote here that 6,000 was out of reach without removing features.

So I removed features, and let the model decide more. Now it is **7,955** lines. Without blank lines, comments and docstrings that is 12,742 lines before and **5,998** after.

Later that day I added rules for what the profile does not say. They cost 199 lines. With a few fixes after that, and without the question about the right to work, the app was at 6,216. The fixes after the first real run and the faster search brought it to **6,288**, over my first limit of 6,000. Reading Word files, the two switches, the hidden Chrome and more fixes from real forms brought it to **6,552**. The limit is now 7,000.

| Gone or smaller | What does it now |
|---|---|
| The skill catalog, splitting a posting into sections, reading years and degrees by rules | One request reads the posting and quotes the profile for each skill. Code checks the quotes |
| Four requests per résumé, with repair steps | One request, asked again only when the answer is broken |
| Guessing the owner's address and city | The page asks once |
| Many rules for single form questions, pay among them | The writer model answers, and the page lists it before Submit |
| Forms with several pages | A Greenhouse form has one |
| The "write it again" buttons, stored documents, the run diary, `reset` | Nothing. I did not need them |

What still holds: masking and the guard on every request, the list of lines shown before anything is sent, the truth check, no model that can submit, private files. Two things changed later: rules answer some legal questions and mark them as assumed, and code can press Submit when I turn auto submit on. Masking gives the same output as before the cut on 4,129 texts. The truth check is less than half as long, and both versions refused all 538 false claims I made by changing a number, a tool, a verb, an employer or the ending of a true line.

## What it costs

- One job site, one model provider, no fully local mode.
- A skipped job cannot be brought back from the page, and a document cannot be rewritten: use both or skip.
- The model's reading decides more, so the same posting can be judged differently on another day.
- A line the model leaves out of a résumé is lost. Nothing fills it in.
- A job that requires a citizenship is always skipped.
- Unusual résumé layouts read worse.
- After a crash the current job starts again. One that may have been sent never does.

## How I know it still works

- **1,592 tests pass** on my Mac.
- **Live runs** with an invented person and with my own résumé: [proof](proof.md). They were before the third pass. Since then I have sent 16 real applications.
- **The live evaluation** ran once on the smaller code and passes every mark: [latest results](../evals/results/latest.md).
- **The rules are still tests.** The core knows nothing about the browser, the database or the model; only `entrypoints/` connects the parts; LangGraph stays in the files listed in [architecture](architecture.md); no model gets a tool that submits.

## Where shrinking hurt

Reviewers who had not done the cutting attacked the result, and found things the tests had missed:

- The smaller privacy filter let through short street forms, such as "Dr" and "Ln", that the old one caught.
- It was sure of a wrong name in 14 of 108 difficult résumés, against 5 before. Now the owner sees the name code found on the check screen, before anything is sent.
- The first small truth check let through 181 of 821 false claims. A later version let through 34; the old, larger one let through 217. I have not repeated this set on the third pass.

## Not checked

- I did not repeat the planted-bug test on today's smaller test suite. On the first pass both the old and the new tests missed 47 of 100 planted bugs in document writing.
- The Windows launcher.
