---
name: live-eval
description: Measure output quality on live NVIDIA runs, or confirm a fix live. Use when asked to evaluate, benchmark, compare prompts or models, or close a known-issues row.
---

# Live evaluation

The evaluation harness (ticket 45j) is not built. There are no automatic quality metrics, no prompt A/B runner and no leak scan. What exists is bounded `run` commands, the run report, model-call traces, the run diary, and reading the documents yourself. Decisions 12 and 15 in [docs/decisions.md](../../../docs/decisions.md) say why quality is measured this way.

## Ask first

Every batch calls a hosted model, which can cost money and sends résumé content out. Before each batch, tell the owner the question being answered, the commands, the board, the number of postings and the model, and wait for an explicit yes. A yes covers that batch only.

## Rules for a batch

- A synthetic résumé only. Give it a Canadian address so `load` records work authorization for a `CA` search.
- `--no-form` on every `run`, so nothing is typed or uploaded to a site.
- A data root and diary directory outside the checkout, so real history and tracked files stay untouched.
- `NVIDIA_API_KEY` comes from the environment or the app's own `.env` loading. Do not read or print it.

## Commands

```bash
export JOB_AGENT_APP_DATA_ROOT="$HOME/workcopilot-eval/<batch>"   # new folder per batch
export JOB_AGENT_RUN_DIARY_DIR="$JOB_AGENT_APP_DATA_ROOT/diary"
.venv/bin/python -m job_automation load /path/to/synthetic-resume.pdf --provider nvidia
.venv/bin/python -m job_automation confirm          # after checking the load summary
.venv/bin/python -m job_automation document-review --set off      # no interactive approval step
.venv/bin/python -m job_automation run --provider nvidia --greenhouse-board TOKEN \
  --title "Software Engineer" --location CA --max-postings 3 --no-form
.venv/bin/python -m job_automation traces 40
```

Each shell call may start fresh, so make sure both variables are set for every command. `--max-postings` takes 1 to 3 and exactly one board, and records no history, so the same batch can be repeated. The title is matched as a whole phrase; zero screened postings usually means the title or location did not match.

## What to read

- The `load` summary against the source résumé: missing or repeated roles, projects, education, skills.
- `output/<run_id>/report.json` under the data root: status and reason per posting.
- Each résumé and letter PDF against the résumé and the posting: facts not in the résumé, wrong employer for a project, missed explicit asks, generic openings, repeated sentences, disagreement between the two, page fill.
- The diary: issue entries and fingerprints.

## What to record

Report in the conversation or PR, with no company names, job titles, URLs or personal values:

- Date, commit, model (`NVIDIA_MODEL` or the default), prompt and renderer versions, and any non-default settings.
- Command, board, and counts: screened, eligible, tailored, parked, failed.
- Model calls, tokens and latency per stage from `traces`.
- Failure codes, and quality findings with counts ("2 of 3 letters repeated the opening").
- What the batch does not show. Three postings are a smoke check, not a measurement, and `--no-form` says nothing about form filling.

To compare two prompts or models, run the same résumé, board and flags for each in separate data roots, and say that postings may have changed between runs.

A live run that confirms a fix lets you remove its known-issues row. If an entry belongs in `docs/run-diary/`, check it for personal or company details before copying it there.
