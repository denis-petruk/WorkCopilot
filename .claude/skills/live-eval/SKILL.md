---
name: live-eval
description: Measure output quality on live NVIDIA runs, or confirm a fix live. Use when asked to evaluate, benchmark, compare prompts or models, or close a known-issues row.
---

# Live evaluation

The harness is described in [evals/README.md](../../../evals/README.md); what it means is in [docs/evaluation.md](../../../docs/evaluation.md).

```bash
.venv/bin/python -m evals run                            # offline safety stages, no key
.venv/bin/python -m evals run --live --repeat 3          # every stage on the live model
.venv/bin/python -m evals run --live --stage tailoring --limit 3
```

## Rules

- A live batch uses the owner's key and quota. Tell the owner the question, the command and the expected number of calls, and wait for a yes that covers that batch.
- Synthetic candidates only. Never read or print the key.
- Never tune on the held-out postings, and report them separately.
- Never loosen a grader or threshold to make a change pass. If a grader is wrong, fix it in its own commit with a test that shows why.
- One run is one sample. Compare changes with repeats, and report the spread and every failed call.
- The graders cannot judge whether a letter is good. Read at least five documents in full and say what is weak.

## After a run

Compare with the committed `evals/results/latest.md`, say what moved and what the run does not show, and commit the new results when they back a change. A live run that confirms a fix lets you remove its row in docs/known-issues.md.
