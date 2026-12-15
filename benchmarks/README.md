# Benchmarks

Every pipeline stage has its own tuning and held-out evaluation suite under `benchmarks/<stage>/`
with code organized in `src/job_automation/benchmarks/`. Offline runs use recorded model outputs
for fast deterministic CI; `--live` swaps in local Ollama on stages `02-match`, `03-tailor`,
`04-forms`, and `16-extraction`.

## How to Run

```bash
# Run all stages offline and refresh this document + pandas charts + CSV
python -m job_automation bench all --update-docs

# Run one stage offline or against local Ollama
python -m job_automation bench 02-match [--live] [--save-dir /tmp/bench-out]

# Compare two saved runs (current vs candidate prompt)
python -m job_automation bench --compare /tmp/bench-out/a.json /tmp/bench-out/b.json

# Re-draw every chart from benchmarks/*/results.json (runs no suite); extra saved runs add a comparison
python -m job_automation bench charts [--runs /tmp/bench-out/a.json /tmp/bench-out/b.json]
```

## Reading the Charts

Each suite folder holds data only (`held-out/`, `tuning/`) plus `results.json`, written by `--update-docs`:
`suite`, `dataset`, `scorer_version`, `prompt_version`, `model`, `split`, one `generated_at` date,
`totals` (accuracy, determinism share, calls/item, p50 ms, gate verdict) and one row per held-out case
(`case_id`, `passed`, `score`, `calls`, `latency_ms`, short `reason` on failure). One script,
`src/job_automation/benchmarks/charts.py`, turns those files into SVGs (same input, same bytes):

- `charts/<suite>.svg`: what the suite measures in plain words; accuracy bar with the dashed pass
  threshold; determinism bar (share of items decided with 0 model calls); calls/item; p50 latency;
  one green (pass) or red (fail) bar per case with its id, failures first; when `--runs` gives two or
  more runs of the suite, a block showing the change between runs.
- `charts/overview.svg`: every suite side by side with its gate verdict.

## Stage Coverage

| Stage | Focus |
| --- | --- |
| `02-match` | Job requirement extraction, skill matching, and routing (advance / close / park / drop) |
| `03-tailor` | Grounded résumé & cover-letter tailoring with zero unsupported claims and untouched facts |
| `04-forms` | ATS form field mapping, CAPTCHA detection, file upload routing, and final submission gate |
| `05-resolve` | Parked-posting resolution, scope isolation, and gap-ranked recommendations |
| `07-run` | End-to-end `run` use case: search, match, tailoring and the form stage, one posting per run |
| `11-pipeline` | Bounded single-posting pipeline: JobSpy -> JD extraction -> match -> PDF tailoring |
| `16-extraction` | Structured any-of job requirements and résumé skill recall (tuning & held-out splits) |

## Latest Snapshot (2026-12-15, `offline-recorded`)

![All benchmark suites at a glance](charts/overview.svg)

- [`02-match`](charts/02-match.svg): does the matcher keep or skip the right postings
- [`03-tailor`](charts/03-tailor.svg): does the tailored résumé stay true to the candidate's real experience
- [`04-forms`](charts/04-forms.svg): does the form filler put the right answer in the right field
- [`05-resolve`](charts/05-resolve.svg): does a parked posting get resolved and the right gaps get recommended
- [`07-run`](charts/07-run.svg): does each `run` end with the right outcome per posting
- [`11-pipeline`](charts/11-pipeline.svg): does one posting go from search to tailored PDF with the right result
- [`16-extraction`](charts/16-extraction.svg): does the model read requirements and résumé skills out of the text

Raw metrics: [`metrics_latest.csv`](metrics_latest.csv); per-case results: `benchmarks/<suite>/results.json`.

| Stage | Prompt Version | Accuracy | Calls/Item | Det. Share | p50 ms | Gate |
| --- | --- | ---: | ---: | ---: | ---: | :---: |
| `02-match` | `job-model-extract-v8` | 0.8132 | 1.08 | 0.08 | 6.31 | PASS |
| `03-tailor` | `tailoring-draft-v5` | 1 | 1.129 | 0.0645 | 12.76 | PASS |
| `04-forms` | `form-answers-v3` | 1 | 0.6757 | 0.6757 | 0.55 | PASS |
| `05-resolve` | `recommend-v1` | 1 | 0.3333 | n/a | 1.62 | PASS |
| `07-run` | `form-answers-v3` | 1 | 3.227 | 0.0909 | 53.5 | PASS |
| `11-pipeline` | `job-model-extract-v8` | 1 | 1.21 | 0.2105 | 12.1 | PASS |
| `16-extraction` | `job-model-extract-v8` | 1 | 1.011 | n/a | 0.53 | PASS |

## Prompt Revision History

Every `--update-docs` run with a ticket also appends one row per suite to `history.csv` (append-only).

| Date | Stage | Prompt Version | Mode | Accuracy | Calls/Item | Gate |
| --- | --- | --- | --- | ---: | ---: | :---: |
<!-- PROMPT_HISTORY_START -->
| 2026-12-15 | `03-tailor` | `tailoring-draft-v5` | offline-recorded | 1 | 1.095 | PASS |
| 2026-12-15 | `02-match` | `job-model-extract-v8` | offline-recorded | 0.8132 | 1.08 | PASS |
| 2026-12-15 | `11-pipeline` | `job-model-extract-v8` | offline-recorded | 1 | 1.21 | PASS |
| 2026-12-15 | `16-extraction` | `job-model-extract-v8` | offline-recorded | 1 | 1.011 | PASS |
| 2026-12-14 | `04-forms` | `form-answers-v3` | offline-recorded | 1 | 0.2143 | PASS |
| 2026-12-14 | `07-run` | `form-answers-v3` | offline-recorded | 1 | 2.5 | PASS |
| 2026-12-13 | `03-tailor` | `tailoring-draft-v4` | offline-recorded | 1 | 1 | PASS |
| 2026-12-13 | `02-match` | `job-model-extract-v7` | offline-recorded | 0.8132 | 1.08 | PASS |
| 2026-12-13 | `11-pipeline` | `job-model-extract-v7` | offline-recorded | 1 | 0.9048 | PASS |
| 2026-12-13 | `16-extraction` | `job-model-extract-v7` | offline-recorded | 1 | 1.012 | PASS |
| 2026-12-12 | `03-tailor` | `tailoring-draft-v3` | offline-recorded | 1 | 1 | PASS |
| 2026-12-12 | `02-match` | `job-model-extract-v6` | offline-recorded | 0.8132 | 1.08 | PASS |
| 2026-12-12 | `11-pipeline` | `job-model-extract-v6` | offline-recorded | 1 | 0.9 | PASS |
| 2026-12-12 | `16-extraction` | `job-model-extract-v6` | offline-recorded | 1 | 1.012 | PASS |
| 2026-12-11 | `02-match` | `job-model-extract-v5` | offline-recorded | 0.8132 | 1.08 | PASS |
| 2026-12-11 | `03-tailor` | `tailoring-draft-v2` | offline-recorded | 1 | 1 | PASS |
| 2026-12-11 | `04-forms` | `form-answers-v2` | offline-recorded | 1 | 0.1053 | PASS |
| 2026-12-11 | `05-resolve` | `recommend-v1` | offline-recorded | 1 | 0.3333 | PASS |
| 2026-12-11 | `07-run` | `form-answers-v2` | offline-recorded | 1 | 2.818 | PASS |
| 2026-12-11 | `11-pipeline` | `job-model-extract-v5` | offline-recorded | 1 | 0.8889 | PASS |
| 2026-12-11 | `16-extraction` | `job-model-extract-v5` | offline-recorded | 1 | 1.012 | PASS |
