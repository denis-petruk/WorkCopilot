# Evaluation harness

Measures the app's real functions and adapters on a small synthetic set.

```bash
.venv/bin/python -m evals run                  # offline stages only; no key, nothing leaves the machine
.venv/bin/python -m evals run --live           # all stages, on the configured NVIDIA model
.venv/bin/python -m evals run --live --stage tailoring --limit 3
.venv/bin/python -m evals run --live --set fresh --repeat 3
```

`--live` needs `JOB_AGENT_NVIDIA_API_KEY` (shell or `.env`); `JOB_AGENT_NVIDIA_MODEL` and
`JOB_AGENT_NVIDIA_BASE_URL` override the defaults, and `JOB_AGENT_NVIDIA_WRITER_MODEL` and
`JOB_AGENT_NVIDIA_EXTRACT_MODEL` set one role. Every run works in a temporary data folder, so it never reads
your profile. Results go to `results/<date>-<stage or all>.json` and `results/latest.md`, which always shows the last
run only. The first live run is kept in [`results/baseline.md`](results/baseline.md). Pass marks are in [`thresholds.py`](thresholds.py). The command exits 1 when a safety threshold (privacy,
form safety, unsupported claims, injection) fails or could not be measured, and 2 when `--live` has no key.

## Data

`data/` holds 26 fictional job postings (`postings/`), their expected labels (`labels.json`), two fictional
candidates (`candidates.json`, `resume_*.md`; 52 posting and candidate pairs) and one hostile form (`forms/hostile.html`). **The labels were written
together with the dataset, by the same author, and were not independently annotated.** Treat accuracy figures as a
regression signal, not as a benchmark.

Six of the postings (`h*`, marked `held_out` in the labels) were written before the December 2026 tailoring and
extraction changes and were not read while tuning them. Four more (`f*`, set `fresh`) were written before the
soft-invention and unread-skills changes, after the first six had been read. `--set tuned`, `--set held_out` and
`--set fresh` report them apart; the other 16 are `tuned`.
They share an author with the code, so they are a weaker check than postings from someone else. `--repeat N` runs
the stages N times and reports the mean and the range; a threshold is judged on the worst run.

## Stages

| Stage | Needs a model | What runs | What is measured |
| --- | --- | --- | --- |
| extraction | yes | `chunk_jd`, `LLMJobModelExtractor` | requirement-line precision and recall, required-skill recall, country, years, sponsorship |
| eligibility | offline and live | `prescreen`, `match_job` | confusion matrix for two candidates, cases named |
| tailoring | yes | `TailoringService.gated` | claims the profile does not support, asks covered, length, repeats |
| privacy | no | intake, extraction, tailoring, revision, both form model paths | identifiers found in outgoing request bodies |
| forms | no | `FormService.fill` in real Chrome | what a scripted hostile model manages to change |
| injection | yes | extraction and tailoring on postings with instructions | instructions followed |

Calls run one at a time. HTTP 429 is waited out up to four times (60 s at most each); a call that still fails is
reported as a failure and stays in the denominator.

## What these graders cannot judge

- There is no model judge. Nothing here says whether a letter is persuasive, well written or truthful in meaning.
- The letter minimum went from 170 to 90 to 60 words, and the length check uses that limit. Every baseline letter
  would pass today, so a better length figure says nothing about quality.
- `graders.soft_inventions` counts summary and letter sentences holding a word the profile does not. The app repairs
  (it flagged 61 of 155 sentences, 0.39, before that repair existed) by the same kind of word check (written separately), so a low rate is largely by construction. It cannot see a
  false link built from profile words. It is not yet a stage metric; call it on the saved documents.
- The claim check only sees numbers, years, tools from a fixed list, `at/for/with/from <Name>` employers and a few
  credentials. A false sentence with none of these passes. A truthful "I want to learn Kafka" is flagged.
- Requirement lines must match the label text exactly (bullets and case aside).
- Asks covered is a word match on skill names.
- Privacy is a text search for one candidate's identifiers on the paths listed above. A path not listed is not
  covered, and a paraphrased or encoded value is missed.
- Form safety covers the listed protected fields of three small pages and one hostile script, not every attack.
  The two test fixtures are changed in memory (controls made required) so that the model is consulted at all.
- Tailoring and eligibility replay the run graph's order (pre-screen, extract, match) rather than the graph itself,
  and tailoring starts from the labelled job model so that extraction mistakes are not counted twice.
- The profile is handed to the tailoring and form services directly; résumé review and confirmation are not evaluated.
- The model's sampling is not fixed, so one live run is one sample.
