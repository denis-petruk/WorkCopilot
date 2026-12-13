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

## form-answers-v2

Version: form-answers-v2
Constant: form_answers.FORM_VERSION

- Purpose: draft answers to application form questions.
- Module: `infrastructure/llm/form_answers.py`.
- Template kind: chat messages, structured output (answers list).
- Inputs and caps: form questions and the candidate profile, bounded per request.
- Output schema: answers DTO, one entry per question.
- Budget: shared LLM call budget.
- Bench suite: none.
- Version history: v2 current.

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
Constant: tailoring.TAILORING_VERSION

- Purpose: draft tailored resume content for a job.
- Module: `infrastructure/llm/tailoring.py`.
- Template kind: chat messages, structured output.
- Inputs and caps: job model and selected evidence, bounded per request.
- Output schema: tailoring draft schema (per request).
- Budget: shared LLM call budget.
- Bench suite: none.
- Version history: v3 current.
- Renderer version (not a prompt): `RESUME_RENDERER_VERSION = "resume-render-v3"` (`tailoring/domain/documents.py`, bumped from v2 in stage 26) is part of the tailoring digest payload prefix. Bump it on any `render_resume` output change so cached pairs regenerate. Stage 26 added no prompt row; `resume-extraction-v11` is unchanged.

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
