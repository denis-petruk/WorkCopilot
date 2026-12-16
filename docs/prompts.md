# Prompt Registry & Examples

Every LLM prompt in `job_automation` lives next to its adapter under `src/job_automation/infrastructure/llm/` (or `src/job_automation/orchestration/form_graph.py` for the form tool loop) and carries a module-level `*_VERSION` constant.

**Guardrail for contributors:** `tests/infrastructure/llm/test_prompt_registry.py` inspects every `*_VERSION` constant by AST and fails CI if you bump a version in code without updating its `Version:` line in this file.

Every prompt follows four shared conventions:
- **Untrusted text is always fenced** inside XML-style tags (`<untrusted_resume_data>`, `<untrusted_job_chunks>`, `<untrusted_posting>`, `<untrusted_dom>`) with explicit instructions to ignore commands inside them.
- **Structured output only:** Calls use Pydantic JSON schemas (`with_structured_output` or `bind_tools`), never regex scraping of free-form prose.
- **Hard token & character caps:** Calculated up front via `infrastructure/llm/budget.py` so oversized inputs fail closed (`LLMContextOverflow`) instead of silently truncating.
- **Metadata-only tracing:** Traces log `prompt_version`, token counts, and latency—never raw prompt text or personal data.

---

## resume-extraction-v12

Version: resume-extraction-v12
Constant: resume_parser.RESUME_EXTRACTION_VERSION

- **What it does:** Turns a PII-scrubbed master résumé into a structured `ExtractedResume` DTO (name, summary, roles, projects, education, credentials, languages, links, and categorized skills).
- **Module & model role:** `src/job_automation/infrastructure/llm/resume_parser.py` · `MODEL_EXTRACT`
- **Template & budget:** LangChain `ChatPromptTemplate` + 2 cached `FewShotChatMessagePromptTemplate` examples (`resume_few_shot.json`) + `<untrusted_resume_data>`. Default `num_ctx = 16,384`, `max_tokens = 8,192`, at most 1 retry at temperature `0.3` on schema failure.
- **Why it is shaped this way:** Contact details (email, phone, street/postal address) and hard PII are scrubbed locally *before* this prompt runs. In `v12`, the prompt omits null scalar fields and empty arrays to reduce wire tokens while still requiring `complete: true`, excludes planned/unverified/current-study/CPD tracks, extracts leadership roles, position locations, project `Status:` caveats, separated education credentials/expected dates and credential issuers, and keeps entry skills scoped to their entries rather than duplicating them in top-level `skills`.

### Example

**Input:**
```text
<untrusted_resume_data>
Maya Lin
Summary
Software developer building local tooling.
Experience
Junior Backend Developer, Northbeam Labs · Halifax, NS, Canada · 2025-06 to Present
- Reduced API response latency by 35% by batching SQLite reads.
Projects
Query Bench — Local SQLite benchmarking harness
Technologies: SQL, Python
- Benchmarked parameterized SQL joins.
Status: Early-stage prototype
Skills
Languages: Python, SQL
</untrusted_resume_data>
```

**Expected structured output (abbreviated):**
```json
{
  "first_name": "Maya",
  "last_name": "Lin",
  "professional_summary": "Software developer building local tooling.",
  "experience": [
    {
      "company": "Northbeam Labs",
      "title": "Junior Backend Developer",
      "location": "Halifax, NS, Canada",
      "start_date": "2025-06",
      "end_date": "Present",
      "skills": ["SQLite"],
      "highlights": ["Reduced API response latency by 35% by batching SQLite reads."]
    }
  ],
  "projects": [
    {
      "name": "Query Bench",
      "description": "Local SQLite benchmarking harness",
      "skills": ["SQL", "Python"],
      "highlights": ["Benchmarked parameterized SQL joins.", "Status: Early-stage prototype"]
    }
  ],
  "skills": [
    {"name": "Python", "source_category": "Languages"},
    {"name": "SQL", "source_category": "Languages"}
  ],
  "complete": true
}
```

---

## job-model-extract-v8

Version: job-model-extract-v8
Constant: job_inference.JOB_MODEL_VERSION

- **What it does:** Extracts structured hiring requirements (`countries`, `sponsorship`, `clearance_required`, `min_years`, `required_skills`, `preferred_skills`, `degree`, `non_skill_requirements` with `any_of` alternatives, and verbatim lines from `unlabeled` text) from deterministic JD chunks.
- **Module & model role:** `src/job_automation/infrastructure/llm/job_inference.py` · `MODEL_EXTRACT`
- **Template & budget:** LangChain `ChatPromptTemplate` + 1 `FewShotChatMessagePromptTemplate` example + `<untrusted_job_chunks>`. One call per uncached JD (0 calls on `job_model_cache` hit), `max_tokens = 1,500`.
- **Bench suites:** `02-match`, `11-pipeline`, `16-extraction`.
- **Why it is shaped this way:** Python already owns the title, company, headed `requirements`, and `duties`, so the model spends its entire output budget on structured fields, alternative groups (`"Spring, Quarkus or Micronaut"`), and recovering requirements hidden under missing headings. Every model-returned line is verified verbatim against the source chunks before storage. Deterministic post-processing strips metadata footers, recalls verbatim skill keywords from requirement lines, and verifies sponsorship denials against explicit job-text denial patterns.

### Example

**Input:**
```text
<untrusted_job_chunks>
{
  "about_company": "Who we are\nAcme builds tools.",
  "requirements": "Requirements\n- 5+ years of Java\n- Experience with Spring, Quarkus or Micronaut\n- Must be eligible to work in Germany\n- Kafka is a plus",
  "keywords": "Java, Kafka",
  "unlabeled": "You need a valid work permit; we cannot sponsor visas.\nDegree in CS, or two years of experience, or a portfolio.\nYou will build Kafka pipelines.\nBonus: Redis."
}
</untrusted_job_chunks>
```

**Expected structured output:**
```json
{
  "countries": ["DE"],
  "sponsorship": "not_offered",
  "clearance_required": false,
  "min_years": null,
  "required_skills": [
    {"name": "Java", "min_years": 5},
    {"name": "Spring", "min_years": null},
    {"name": "Quarkus", "min_years": null},
    {"name": "Micronaut", "min_years": null}
  ],
  "preferred_skills": ["Kafka"],
  "degree": null,
  "requirement_lines": ["Degree in CS, or two years of experience, or a portfolio."],
  "duty_lines": ["You will build Kafka pipelines."],
  "preferred_lines": ["Bonus: Redis."],
  "non_skill_requirements": [
    {
      "kind": "degree",
      "line": "Degree in CS, or two years of experience, or a portfolio.",
      "any_of": ["Degree in CS", "two years of experience", "a portfolio"]
    }
  ]
}
```

---

## skills-propose-relations-v1

Version: skills-propose-relations-v1
Constant: skill_relation_proposer.SKILL_RELATION_VERSION

- **What it does:** Proposes typed skill graph edges (`equivalent_to`, `implies`, `related_to`) among supplied skill names during catalog enrichment (`enrich-skills`). All proposals are validated for cycles and unknown names in Python before saving.
- **Module & model role:** `src/job_automation/infrastructure/llm/skill_relation_proposer.py` · `MODEL_EXTRACT`
- **Template & budget:** System rules + JSON array inside `<untrusted_skill_names>`. `context_limit = 8,192`, `max_tokens = 512`, 0 retries by default.

### Example

**Input:**
```text
<untrusted_skill_names>
{"skill_names":["FastAPI","Python","Postgres","PostgreSQL","Docker"]}
</untrusted_skill_names>
```

**Expected structured output:**
```json
{
  "relations": [
    {"source": "FastAPI", "target": "Python", "relation": "implies"},
    {"source": "Postgres", "target": "PostgreSQL", "relation": "equivalent_to"}
  ],
  "complete": true
}
```

---

## tailoring-draft-v5

Version: tailoring-draft-v5
Constant: tailoring.TAILORING_VERSION

- **What it does:** Same combined draft call as v4, with short position ids (`P1..Pn`) in the brief, a 9,000-char facts cap with a 2-fact floor per position, commute claims grounded only in posting facts, no apology framing, and anchored dates.
- **Letter gate:** 170-320 words (`LETTER_WORDS`); letter-length revisions name the current count and the delta.
- **Module & model role:** `src/job_automation/infrastructure/llm/tailoring.py` · `MODEL_WRITER`
- **Bench suite:** `03-tailor`.

## tailoring-draft-v4

Version: tailoring-draft-v4
(superseded by tailoring-draft-v5 above; constant now documented there)

- **What it does:** Writes the tailored résumé summary, fact-cited position bullets (`3–4` per position), and a 4-paragraph cover letter in **one combined call** (or rewrites only the flagged document on a targeted revision).
- **Module & model role:** `src/job_automation/infrastructure/llm/tailoring.py` (constant defined in `tailoring/domain/documents.py` beside `RESUME_RENDERER_VERSION = "resume-render-v3"`) · `MODEL_WRITER`
- **Template & budget:** LangChain `ChatPromptTemplate` (`system` rules <= 2,400 chars + `human` request and tagged `<untrusted_posting>`, `<context>`, `<facts>` blocks). Guarded input cap `8,000` chars (`_POSTING_CAP = 2,200`, `_FACTS_CAP = 3,600`), `max_tokens = 2,200` within `context_limit = 8,192`. One draft call per uncached posting (0 calls on a digest hit).
- **Bench suite:** `03-tailor`.
- **Why it is shaped this way:** By numbering every confirmed candidate fact (`F1..Fn`) and forcing each bullet to cite its `fact_id`, Python can deterministically verify that no bullet invents tools, employers, or numbers (allowing only exact terms or catalog aliases/parents/children of tools in that cited fact). Python renders headers, dates, employers, skills, education, and certifications separately.

### Benchmark Comparison (v3 → v4 on `03-tailor`)

| Snapshot | Prompt | Accuracy | Calls / Item | Det. Share | Held-Out Quality Gates |
| --- | --- | ---: | ---: | ---: | --- |
| **Before** (`benchmarks/history.csv`) | `tailoring-draft-v3` | `1.0` | `1.0` | `0.125` | Baseline prior to posting-brief & full-profile grounding |
| **After** (`benchmarks/03-tailor/results.json`) | `tailoring-draft-v4` | `1.0` | `1.0` | `0.1176` | `brief_recall = 1.0`, `bullets_kept = 1.0` (floor `0.85`), `unsupported_claim_rate = 0.0`, `invented_detected = 1.0`, `evidence_coverage = 1.0` |

### Example

**Input:**
```text
Write the resume summary, bullets for every position, and the cover letter.

<untrusted_posting>
Backend Engineer at Northbeam Labs
Location: Toronto, ON (Hybrid)
Requirements:
- Python and SQLite or PostgreSQL
- REST API performance tuning
</untrusted_posting>
<context>
Education status: Bachelor of Computer Science (expected 2026-06).
Candidate location: Toronto, ON, Canada.
</context>
<facts>
[pos_1] Junior Backend Developer at Northbeam Labs:
- F1: Reduced API response latency by 35% by batching SQLite reads in Python.
- F2: Built automated pytest and GitHub Actions CI checks for REST endpoints.
</facts>
```

**Expected structured output (abbreviated):**
```json
{
  "resume": {
    "summary": "Backend developer focused on Python REST APIs and SQLite query optimization, currently completing a Computer Science degree (expected June 2026).",
    "positions": [
      {
        "position_id": "pos_1",
        "bullets": [
          {"fact_id": "F1", "text": "Cut Python REST API response latency by 35% by batching SQLite database reads."},
          {"fact_id": "F2", "text": "Automated REST endpoint verification with pytest suites running in GitHub Actions CI."}
        ]
      }
    ]
  },
  "letter": "Four grounded paragraphs naming Northbeam Labs, connecting Python/SQLite/REST evidence, bridging transferable database skills, and closing cleanly."
}
```

---

## form-answers-v3

Version: form-answers-v3
Constant: form_answers.FORM_VERSION

- **What it does:** Answers all remaining unresolved, non-sensitive fields on one application page in a single call, using already-resolved fields as read-only context.
- **Module & model role:** `src/job_automation/infrastructure/llm/form_answers.py` · `MODEL_FORM`
- **Template & budget:** System rules + `<untrusted_posting>`, `<resume>` (hard-PII redacted), `<facts>`, and `<untrusted_fields>`. Character caps (`PromptCaps`: fields 12k, profile 8k, résumé 12k, posting 6k) and `max_output_tokens = 4,096` inside `num_ctx = 16,384`. At most 1 call per distinct page, 0 retries.
- **Safety guard:** Raises `HardPiiBlocked` before constructing any prompt if a hard-PII field reaches the adapter. Python always validates select options against the page's exact DOM options and overrides any legal/profile-owned fields.
- **Bench suite:** `04-forms`.

### Example

**Input:**
```text
<untrusted_posting>
Backend Developer at Acme Corp; country: CA; source: greenhouse
</untrusted_posting>
<facts>
City: Toronto | Country: Canada | Notice period: 0 days
</facts>
<untrusted_fields>
f1 | text | First Name | resolved required
f2 | select | How did you hear about this role? | required | options: Company Website; Job Board; Referral
f3 | text | Earliest start date | required
</untrusted_fields>
```

**Expected structured output:**
```json
{
  "answers": [
    {"id": "f2", "value": "Job Board", "error": ""},
    {"id": "f3", "value": "Immediately", "error": ""}
  ]
}
```

---

## form-open-writer-v1

Version: form-open-writer-v1
Constant: form_open_writer.FORM_OPEN_WRITER_VERSION

- **What it does:** Drafts concise, truthful prose for non-legal open-ended application questions (for example, "Why do you want to work here?") when called by `FormToolbox.draft_open_response` inside the Auth + Form tool loop.
- **Module & model role:** `src/job_automation/infrastructure/llm/form_open_writer.py` · `MODEL_WRITER` (at `writer_temperature = 0.3`)
- **Template & budget:** LangChain `ChatPromptTemplate` with `<untrusted_dom>` + hard-PII-redacted `<untrusted_resume_context>` (capped at 10,000 chars), `max_tokens = 2,048`, 0 retries. Deterministically filters out any hard-PII or legal/sensitive question before calling the model.
- **Bench suites:** `04-forms`, `07-run`.

### Example

**Input:**
```text
<untrusted_dom>
Posting: Backend Developer at Acme Corp
Questions:
- f9 | textarea | Why are you interested in this role at Acme Corp?
</untrusted_dom>
<untrusted_resume_context>
Junior Backend Developer — built Python REST services, batched SQLite queries to cut latency by 35%, and shipped GitHub Actions CI pipelines.
</untrusted_resume_context>
```

**Expected structured output:**
```json
{
  "answers": [
    {
      "id": "f9",
      "value": "My recent work building Python REST APIs, tuning SQLite query latency by 35%, and automating CI pipelines aligns directly with Acme Corp's Backend Developer role."
    }
  ]
}
```

---

## Bounded Auth & Form Tool Loop (`form-tool-v1`)

The bounded tool loop in `src/job_automation/orchestration/form_graph.py` (`LangGraphFormToolLoop`) does not use a separate `*_VERSION` constant in `infrastructure/llm/`; it binds 11 allowlisted tools to `MODEL_FORM` at temperature `0.0` (caps: `8` LLM calls, `12` tool steps, `3` empty repeats, no SQLite checkpointer, zero submit tools).

### Example Tool-Call Sequence

1. Model calls `inspect_page()` → receives sanitized `<untrusted_dom>` showing `auth_step: "email_first"` and visible email + continue button controls.
2. Model calls `check_site_credential()` → receives opaque handle `{"exists": true, "handle": "cred_1"}` (never the raw password).
3. Model calls `fill_auth_credentials(handle="cred_1", submit_control_id="auth_next")` → Python types credentials and advances to verification code screen.
4. Model calls `fetch_email_verification_code(purpose="login_code")` → Python queries MCP/IMAP mail for that domain and returns `{"otp_handle": "otp_1"}`.
5. Model calls `apply_email_verification_code(otp_handle="otp_1", submit_control_id="auth_verify")` → Python types the code and purges `otp_1` immediately.
6. On the form page, model calls `draft_open_response(field_ids=["f9"])` and `fill_form_fields(answers={"f2": "Job Board"})`, then stops—handing control back to Python for human final review and `SubmissionGate`.

---

## recommend-v1

Version: recommend-v1
Constant: recommend.RECOMMEND_VERSION

- **What it does:** Suggests up to 3 portfolio projects and 3 certifications that close the most common skill gaps across applied and close-match postings at the end of a run.
- **Module & model role:** `src/job_automation/infrastructure/llm/recommend.py` · `MODEL_WRITER`
- **Template & budget:** System rules + `<gaps>` list (`gap | jobs: N`). `context_limit = 8,192`, `max_tokens = 800`, 1 call per run (0 if no gaps exist).
- **Bench suite:** `05-resolve`.

### Example

**Input:**
```text
<gaps>
Kubernetes | jobs: 4
GraphQL | jobs: 2
Terraform | jobs: 2
</gaps>
```

**Expected structured output:**
```json
{
  "items": [
    {
      "kind": "project",
      "title": "Containerized GraphQL API deployed on local Kubernetes with Terraform",
      "gaps": ["Kubernetes", "GraphQL", "Terraform"]
    },
    {
      "kind": "certification",
      "title": "Certified Kubernetes Application Developer (CKAD)",
      "gaps": ["Kubernetes"]
    }
  ]
}
```

---

## factual-scorer-v1

Version: factual-scorer-v1
Constant: facts.SCORER_VERSION

- **What it does:** Deterministic benchmark scorer (not an LLM prompt—makes **zero** model calls). Compares extracted skills, years, countries, sponsorship, and `any_of` groups against human-reviewed expected facts in `02-match`.
- **Module:** `src/job_automation/benchmarks/facts.py`
- **Why it is registered here:** Tracking the scorer version alongside prompt versions ensures benchmark history rows stay comparable whenever scoring logic changes.
