# Benchmarks

Every pipeline stage has its own tuning and held-out evaluation suite under `benchmarks/<stage>/`
with code organized in `src/job_automation/benchmarks/`. Offline runs use recorded model outputs
for fast deterministic CI; `--live` swaps in local Ollama on stages `02-match`, `03-tailor`,
`04-forms`, and `16-extraction`.

## How to Run

```bash
# Run all stages offline and refresh this document + pandas charts + CSV
python -m job_automation.bench all --update-docs

# Run one stage offline or against local Ollama
python -m job_automation.bench 02-match [--live] [--save-dir /tmp/bench-out]

# Compare two saved runs (current vs candidate prompt)
python -m job_automation.bench --compare /tmp/bench-out/a.json /tmp/bench-out/b.json
```

## Stage Coverage

| Stage | Focus |
| --- | --- |
| `02-match` | Job requirement extraction, skill matching, and routing (advance / close / park / drop) |
| `03-tailor` | Grounded résumé & cover-letter tailoring with zero unsupported claims and untouched facts |
| `04-forms` | ATS form field mapping, CAPTCHA detection, file upload routing, and final submission gate |
| `05-resolve` | Parked-posting resolution, scope isolation, and gap-ranked recommendations |
| `07-run` | End-to-end multi-posting driver across search, tailoring, forms, and resolution |
| `11-pipeline` | Bounded single-posting pipeline: JobSpy -> JD extraction -> match -> PDF tailoring |
| `16-extraction` | Structured any-of job requirements and résumé skill recall (tuning & held-out splits) |

## Latest Snapshot (2026-12-12, `offline-recorded`)

![Benchmark Accuracy and Deterministic Share](charts/benchmark_accuracy_and_determinism.svg)

![LLM Calls and Latency by Stage](charts/llm_calls_and_latency.svg)

Raw metrics exported via `pandas.DataFrame`: [`metrics_latest.csv`](metrics_latest.csv).

| Stage | Prompt Version | Accuracy | Calls/Item | Det. Share | p50 ms | Gate |
| --- | --- | ---: | ---: | ---: | ---: | :---: |
| `02-match` | `job-model-extract-v6` | 0.8132 | 1.08 | 0.08 | 7.67 | PASS |
| `03-tailor` | `tailoring-draft-v3` | 1 | 1 | 0.1818 | 9.62 | PASS |
| `04-forms` | `form-answers-v2` | 1 | 0.1053 | 0.8947 | 0.13 | PASS |
| `05-resolve` | `recommend-v1` | 1 | 0.3333 | n/a | 1.74 | PASS |
| `07-run` | `form-answers-v2` | 1 | 2.818 | 0.0909 | 271.8 | PASS |
| `11-pipeline` | `job-model-extract-v6` | 1 | 0.9048 | 0.381 | 1.07 | PASS |
| `16-extraction` | `job-model-extract-v6` | 1 | 1.012 | n/a | 0.41 | PASS |

## Prompt Revision History

| Date | Stage | Prompt Version | Mode | Accuracy | Calls/Item | Gate |
| --- | --- | --- | --- | ---: | ---: | :---: |
<!-- PROMPT_HISTORY_START -->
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
