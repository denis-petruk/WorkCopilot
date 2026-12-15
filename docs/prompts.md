# Prompt registry

Every LLM prompt version is a module-level `*_VERSION` constant under `src/job_automation/infrastructure/llm/`. The scorer version lives in `src/job_automation/benchmarks/facts.py`. Each section below records one constant. A test (`tests/infrastructure/llm/test_prompt_registry.py`) reads these constants by AST and fails when a bump is not reflected here.

Rule: when a constant changes, update its `Version:` line and add a line to its version history in the same change.

## resume-extraction-v11

Version: resume-extraction-v11
Constant: resume_parser.RESUME_EXTRACTION_VERSION

- Purpose: extract structured profile data from resume text.
- Module: `infrastructure/llm/resume_parser.py`.
- Template kind: chat messages, structured output.
- Inputs and caps: resume source text, passed through the existing LLM budget guard.
- Output schema: structured resume DTO, validated on read.
- Budget: shared LLM call budget (`infrastructure/llm/budget.py`).
- Bench suite: none directly (resume intake, not a bench suite).
- Version history: v11 current. Earlier versions are not recorded here.

## job-model-extract-v7

Version: job-model-extract-v7
Constant: job_inference.JOB_MODEL_VERSION

- Purpose: extract a structured job model (requirements, skills, seniority) from a job description.
- Module: `infrastructure/llm/job_inference.py`.
- Template kind: chat messages, structured output.
- Inputs and caps: job description body, hashed into the request id; context shaping per architecture section "Job extraction: context shaping".
- Output schema: job model DTO, validated on read. v7 adds `requirement_lines`, `duty_lines`, `preferred_lines` and `non_skill_requirements` (kind, line, any_of); post-processing consumes them: `requirement_lines` feed requirements, `duty_lines` feed duties, `preferred_lines` feed the preferred block, and `non_skill_requirements` feed the non-skill list.
- Budget: shared LLM call budget.
- Bench suite: `02-match`.
- Version history: v7 current (new output fields and few-shot pair; cache key isolates v6 rows). v6 was the prior version. Earlier versions are not recorded here.

## skills-propose-relations-v1

Version: skills-propose-relations-v1
Constant: skill_relation_proposer.SKILL_RELATION_VERSION

- Purpose: propose relations between skills for the skill graph; proposals are reviewed before use.
- Module: `infrastructure/llm/skill_relation_proposer.py`.
- Template kind: chat messages, structured output.
- Inputs and caps: skill names and short descriptions, bounded per request.
- Output schema: list of skill relation proposals.
- Budget: shared LLM call budget.
- Bench suite: none.
- Version history: v1 current.

## form-answers-v3

Version: form-answers-v3
Constant: form_answers.FORM_VERSION

- Purpose: answer every unresolved field of one whole application page in a single call; resolved fields are context only.
- Module: `infrastructure/llm/form_answers.py`.
- Template kind: chat messages, structured output (answers list).
- Inputs and caps: `PromptCaps` chars: fields 12k, profile 8k, resume 12k, posting 6k; output 4,096 tokens. Trim order: posting, resume, profile, option lists over 60 entries. Labels, options and posting are delimited untrusted data; hard_pii labels are refused before the request is built.
- Output schema: answers DTO, one entry per unresolved field id; answers for other ids are discarded.
- Budget: at most one call per page, 0 retries.
- Bench suite: 04-forms.
- Version history: v3 current (whole-page request, resume and posting context, caps). v2 was the prior version.

## form-answers-v2

Version: form-answers-v2
Constant: none (superseded; the current constant is documented in the v3 section above)

- Purpose: draft answers to leftover eligible form fields, facts and posting title only.
- Version history: v2 superseded by v3 in stage 34 (kept for history).

## recommend-v1

Version: recommend-v1
Constant: recommend.RECOMMEND_VERSION

- Purpose: recommendation answer for a job match.
- Module: `infrastructure/llm/recommend.py`.
- Template kind: chat messages, structured output (`RecommendAnswer`).
- Inputs and caps: job and profile summary, bounded per request.
- Output schema: `RecommendAnswer`.
- Budget: shared LLM call budget.
- Bench suite: none.
- Version history: v1 current.

## tailoring-draft-v3

Version: tailoring-draft-v3
Constant: none (superseded; the current constant is documented in the v4 section below)

- Purpose: draft tailored resume content for a job.
- Module: `infrastructure/llm/tailoring.py`.
- Template kind: chat messages, structured output.
- Inputs and caps: job model and selected evidence, bounded per request.
- Output schema: tailoring draft schema (per request).
- Budget: shared LLM call budget.
- Bench suite: none.
- Version history: v3 superseded by v4 in stage 29 (kept for history; cached v3 drafts regenerate under v4).
- Renderer version (not a prompt): `RESUME_RENDERER_VERSION = "resume-render-v3"` (`tailoring/domain/documents.py`, bumped from v2 in stage 26) is part of the tailoring digest payload prefix. Bump it on any `render_resume` output change so cached pairs regenerate. Stage 26 added no prompt row; `resume-extraction-v11` is unchanged.

## tailoring-draft-v4

Version: tailoring-draft-v4
Constant: tailoring.TAILORING_VERSION

- Constant detail: `TAILORING_VERSION: Final[str] = "tailoring-draft-v4"` in `tailoring/domain/documents.py` (beside `RESUME_RENDERER_VERSION`); re-exported by `infrastructure/llm/tailoring.py`. `service._DIGEST_VERSION` is the same constant, so the prompt cache key and the draft digest move together.

- Purpose: draft tailored resume content and cover letter for a job, in one writer call.
- Module: `infrastructure/llm/tailoring.py` (`_WRITER_PROMPT`, a `ChatPromptTemplate`: system rules, human `{request}\n\n{blocks}`; blocks still built with `tag()`).
- Template kind: chat messages, structured output.
- Inputs and caps (scope 3, D7): `max_chars` 8_000; `_POSTING_CAP` 2_200; `_FACTS_CAP` 3_600; system rules pinned <= 2,400 chars; 3,200 arithmetic ceiling; `max_tokens` 2_200 within `context_limit` 8_192. Cap arithmetic is recorded in `docs/workflow.md`.
- Output schema: tailoring draft schema (per request).
- Budget: shared LLM call budget (still one writer call per fresh posting).
- Bench suite: `03-tailor` (new `brief_recall`, `bullets_kept` gates).
- Version history: v4 current. Changes from v3:
  - Brief inputs: `posting_brief` reads posting asks (requirement lines, duties, non-skill asks, degree, years, work mode, location) carried on `Job.asks`; offer and EEO lines are filtered.
  - Relevance cut and pins: profile facts are scored by catalog-term hits and requirement/duty word hits and the lowest-scored are cut; master summary, best coursework and best certification are pinned.
  - Caps re-derived for the larger brief (see Inputs and caps).
  - Prompt: `ChatPromptTemplate`; posting blocks are data; every duty and non-skill ask is addressed only with cited facts, never claimed or denied.
  - Ask and alias rules: a bullet may use an alias or family name of a tool in its cited fact (catalog `skill_kin`: alias, parent and child, never `related_to`); no other tool or number.
  - Grounding: `allowed` is the full confirmed profile (true unselected skills survive); tools absent from the whole profile are still flagged.
  - Trace: the writer record gains the integer key `bullets_dropped` (`result_meta` hook, fail-open).
- Why: F13 and F16 (posting asks ignored), F14 and F15 (relevant facts cut by list order), F19 and F22 (alias bullets and unselected true skills dropped), F35 (explicit asks not addressed).
- Before/after (03-tailor, history column `det_share` per `benchmarks/history.csv`; results from `benchmarks/03-tailor/results.json`):

| Row | prompt | accuracy | calls/item | det_share (history col 8) | results.json |
|---|---|---|---|---|---|
| before (history.csv line 46, stage 28) | tailoring-draft-v3 | 1.0 | 1.0 | 0.125 | n/a (v3 run) |
| after (history.csv line 53, stage 29) | tailoring-draft-v4 | 1.0 | 1.0 | 0.1176 | `benchmarks/03-tailor/results.json` |

- After, new metrics (`results.json`, held-out split): `brief_recall` 1.0; `bullets_kept` 1.0 (gate >= 0.85); `unsupported_claim_rate` 0.0; `invented_detected` 1.0; `calls_per_posting` 1.0; `evidence_coverage` 1.0 on tuning and held-out. Bench 7/7 PASS.
- Renderer version (not a prompt): `RESUME_RENDERER_VERSION = "resume-render-v3"` unchanged in this stage.

## Comparing prompt and model revisions

To check whether a prompt or model change helps, run the live sweep twice into two folders and compare the saved suite results:

1. Run the current revision: `python -m job_automation bench all --live --save-dir DIR_A`.
2. Change the prompt version or the configured model, then run `python -m job_automation bench all --live --save-dir DIR_B`.
3. Compare suite by suite: `python -m job_automation bench --compare DIR_A/<suite>.json DIR_B/<suite>.json`.

Each folder holds `live-sweep.md` (one row per suite: `prompt_version`, `model`, accuracy, Δ acc against the offline baseline, calls/item, Δ calls, p50 ms, token totals and status). Compare the rows in the two `live-sweep.md` files, then use `--compare` for the per-case detail. Use fresh folders, not `bench-sweeps` defaults reused across revisions, so the two runs stay apart. The live sweep is a manual step and is never run in CI. `bench all --live` does not accept `--update-docs`, so sweep output never reaches the committed docs.

## Scorer versions

Scorer versions are not LLM prompts. They make no model calls.

### factual-scorer-v1

Version: factual-scorer-v1
Constant: facts.SCORER_VERSION

- Purpose: score factual accuracy of benchmark outputs against expected facts.
- Module: `benchmarks/facts.py`.
- Calls: zero.
- Bench suites: all suites that report accuracy.
- Version history: v1 current.
