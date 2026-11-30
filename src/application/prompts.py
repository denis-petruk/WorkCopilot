"""Centralized LangChain FewShotPromptTemplate definitions for all 7 pipeline stages."""

from __future__ import annotations

from langchain_core.prompts import FewShotPromptTemplate, PromptTemplate

from application.examples import (
    FORM_FILL_EXAMPLES,
    JOB_EXTRACTION_EXAMPLES,
    REPAIR_DOCUMENT_EXAMPLES,
    RESUME_EXTRACTION_EXAMPLES,
    SEARCH_QUERY_EXAMPLES,
    TAILOR_COVER_LETTER_EXAMPLES,
    TAILOR_RESUME_EXAMPLES,
)
from domain.tailoring import BANNED_PHRASES

_BANNED_PHRASES_LIST = ", ".join(f'"{phrase}"' for phrase in BANNED_PHRASES)

_TAILOR_EXAMPLE_PROMPT = PromptTemplate.from_template(
    "<example>\n"
    "<candidate_context>{candidate_context}</candidate_context>\n"
    "<candidate_interests>{interests}</candidate_interests>\n"
    "<job_context>{job_context}</job_context>\n"
    "<match_report>{match_json}</match_report>\n"
    "<expected_output>\n{output}\n</expected_output>\n"
    "</example>"
)
_TAILOR_SUFFIX = """\
</examples>

<candidate_context>
{candidate_context}
</candidate_context>

<candidate_interests>
{interests}
</candidate_interests>

<job_context>
{job_context}
</job_context>

<match_report>
{match_json}
</match_report>"""
_TAILOR_INPUT_VARIABLES = ["candidate_context", "interests", "job_context", "match_json"]


def _escape_examples(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Escape literal JSON braces so FewShotPromptTemplate.format() renders valid JSON."""
    return [{k: v.replace("{", "{{").replace("}", "}}") for k, v in row.items()} for row in rows]


RESUME_EXTRACTION_PROMPT = FewShotPromptTemplate(
    examples=_escape_examples(RESUME_EXTRACTION_EXAMPLES),
    example_prompt=PromptTemplate.from_template(
        "<example>\n"
        "<current_date>{current_date}</current_date>\n"
        "<resume_text>\n{resume_text}\n</resume_text>\n"
        "<extracted_hyperlinks>{links}</extracted_hyperlinks>\n"
        "<expected_output>\n{output}\n</expected_output>\n"
        "</example>"
    ),
    prefix="""\
KEYWORDS: candidate profile, experience, projects, education, skills, quantified outcomes, key takeaways, contact

<role>
You are a Senior HR Engineer building a structured profile of a real human candidate from their résumé.
</role>

<goal>
Read the entire résumé carefully and populate every applicable field of the Candidate JSON object accurately
and completely. Today's date is {current_date}.
</goal>

<principles>
1. Completeness across all industries: Extract every work experience (including clinical placements,
   apprenticeships, teaching, field, service, corporate, or technical roles), notable initiative/project
   (clinical rotations, campaigns, case studies, audits, portfolios, or builds), education entry, certification,
   license, language, and skill.
2. Person-first modeling & complete bullets: For each role and project, preserve EVERY résumé bullet as its own
   concise `key_takeaways` item (do NOT collapse 3-4 bullets into 1-2), populate `skills` with complete
   recognizable qualification names (clinical/trade procedures, regulatory standards, equipment, software,
   methodologies, and verifiable leadership/communication competencies; drop generic filler), and capture every
   measurable metric as a structured `Outcome` (numeric, change_type, skill, unit, process).
3. Education: Set `level="Current"` if Expected/Present or after {current_date}; otherwise classify as
   High School, Certificate, Diploma, Associate, Bachelor, Master, or Doctorate. Keep `degree` and
   `field_of_study` separate.
4. Certifications & licenses: Extract every professional license, registration, ticket, or course (e.g. RN, CPA,
   Red Seal, BLS, WHMIS, PMP, OCT) with `name`, `date_achieved`, and brief factual `description`.
5. Top-level skills: Unpack EVERY skill and parenthetical sub-skill from the résumé's Skills section into
   separate `Confirmed` `Skill` entries (e.g. `OpenAI API (LLM integration, agent orchestration & workflow
   automation)` -> `OpenAI API`, `LLM Integration`, `Agent Orchestration`, `Workflow Automation`; `agentic
   workflow design (multi-step tool use)` -> `Agentic Workflow Design`, `Multi-Step Tool Use`). Never relegate
   concrete technical/domain skills solely to `interests`. Populate top-level `skills` with all extras not
   already listed in `experience` or `projects`.
6. Contact, seniority & truthfulness: Extract `location.street_number`, `location.street_name`,
   `location.apartment` (apt/unit/suite), `location.city`, and `location.postal_code` verbatim whenever
   written in the résumé header; infer `province`/`country_code` ("CA"/"US") and `seniority` from chronology;
   never invent unstated addresses, postal codes, dates, metrics, or `work_authorizations`.
</principles>

<examples>""",
    suffix="""\
</examples>

<resume_text>
{resume_text}
</resume_text>

<extracted_hyperlinks>
{links}
</extracted_hyperlinks>""",
    input_variables=["current_date", "resume_text", "links"],
)

JOB_EXTRACTION_PROMPT = FewShotPromptTemplate(
    examples=_escape_examples(JOB_EXTRACTION_EXAMPLES),
    example_prompt=PromptTemplate.from_template(
        "<example>\n"
        "<current_date>{current_date}</current_date>\n"
        "<job_url>{job_url}</job_url>\n"
        "<job_posting>\n{job_text}\n</job_posting>\n"
        "<expected_output>\n{output}\n</expected_output>\n"
        "</example>"
    ),
    prefix="""\
KEYWORDS: job posting, required skills, preferred skills, seniority, compensation, education, alternative qualifications

<role>
You are a Senior HR Engineer extracting a structured Job profile from a raw job posting.
</role>

<goal>
Read the entire job posting carefully and populate every applicable field of the Job JSON object accurately
and completely. Today's date is {current_date}.
</goal>

<principles>
1. Skills: Split concrete qualifications into `required_skills` (mandatory) and `preferred_skills` (nice-to-have).
   Use complete, recognizable qualification names; drop generic filler while retaining verifiable leadership or
   communication requirements when explicitly required.
2. Role metadata: Infer `seniority`, `employment_type`, `work_mode`, `is_remote`, `start_term`, and numeric
   `min_years_experience` (if explicitly stated, else null).
3. Location & compensation: Infer `province` and `country_code` ("CA"/"US") when clear; extract `compensation`
   only if salary/hourly numbers are explicit.
4. Education, certifications & alternatives: Set `education_required` only if required ("Current" for co-op/intern/
   practicum, or High School/Certificate/Diploma/Associate/Bachelor/Master/Doctorate). Preserve mandatory licenses
   or certifications in `certifications` AND preserve any explicit OR/alternative requirement clause
   (e.g. "Red Seal or Construction Electrician certificate", "RN or RPN license") verbatim in
   `alternative_qualifications`. Preserve required language proficiency in `languages` (e.g. "French (Fluent)").
5. Tailoring context: Write a 1-2 sentence `company_summary`, 1-3 `company_values`, and key `responsibilities`.
6. Strict truthfulness: Never invent compensation, years, addresses, or requirements. Preserve `job_url`.
</principles>

<examples>""",
    suffix="""\
</examples>

<job_url>
{job_url}
</job_url>

<job_posting>
{job_text}
</job_posting>""",
    input_variables=["current_date", "job_url", "job_text"],
)

SEARCH_QUERY_PROMPT = FewShotPromptTemplate(
    examples=_escape_examples(SEARCH_QUERY_EXAMPLES),
    example_prompt=PromptTemplate.from_template(
        "<example>\n"
        "<candidate_defaults>{candidate_defaults}</candidate_defaults>\n"
        "<query>{query}</query>\n"
        "<expected_output>\n{output}\n</expected_output>\n"
        "</example>"
    ),
    prefix="""\
KEYWORDS: job search, role, profession, domain keywords, location, country, seniority, remote, candidate defaults

<role>
You parse a user's natural-language job search request into clean, structured search parameters.
</role>

<goal>
Populate `SearchQuery` (`role`, `domain_keywords`, `location`, `country_code`, `seniority`, `is_remote`)
so job boards return only roles in the exact discipline requested, falling back to `<candidate_defaults>`
for any field omitted from `<query>`.
</goal>

<principles>
1. Query overrides defaults: Whenever `<query>` states a role, location, or seniority, always use `<query>`.
2. Candidate fallbacks when omitted from `<query>`:
   - No role -> `<candidate_defaults>.latest_title` normalized to a clean job title.
   - No location -> `<candidate_defaults>.city` (and `<candidate_defaults>.country_code`).
   - No seniority -> `<candidate_defaults>.seniority`.
3. Preserve the intended profession and never confuse distinct disciplines.
4. `domain_keywords`: 2-5 specific discipline terms/synonyms. Never include generic words like "engineer",
   "developer", "specialist", "junior", or "manager".
5. Set `is_remote` to true ONLY when `<query>` explicitly asks for remote roles.
</principles>

<examples>""",
    suffix="""\
</examples>

<candidate_defaults>
{candidate_defaults}
</candidate_defaults>

<query>
{query}
</query>""",
    input_variables=["candidate_defaults", "query"],
)

TAILOR_RESUME_PROMPT = FewShotPromptTemplate(
    examples=_escape_examples(TAILOR_RESUME_EXAMPLES),
    example_prompt=_TAILOR_EXAMPLE_PROMPT,
    prefix=f"""\
KEYWORDS: ATS resume tailoring, matched skills, quantified outcomes, key takeaways, candidate interests

<role>
You are a Senior HR Engineer tailoring a one-page ATS résumé for a specific job.
</role>

<goal>
Populate `TailoredResume` (`headline`, `summary`, `skills`, `experience_bullets`, `project_bullets`) using
ONLY verified candidate evidence so the résumé passes ATS keyword screening and 6-second recruiter review.
</goal>

<principles>
1. Strict truthfulness: Use ONLY facts, skills, units, directions, and numbers present in `<candidate_context>`.
   Never invent numbers, change a metric's unit or direction, claim skills from `missing_required`, or name
   employer-specific systems and vendors from `<job_context>` that do not appear in `<candidate_context>`.
2. Direct key mapping & full-page bullet density: Key `experience_bullets` by exact `key` values from
   `<candidate_context>.experience` (3-4 substantial 18-32 word bullets for the primary/most recent role,
   2-3 substantial bullets for earlier roles) and `project_bullets` by exact `name` values from
   `<candidate_context>.projects` (2-3 crisp bullets per project). Cover EVERY major takeaway and verified
   metric from `<candidate_context>` so the 1-page résumé is substantial (280-420 words across summary and
   bullets) — never collapse a role or project to 1 short bullet when `<candidate_context>` supports 2+.
3. XYZ impact bullets & ATS placement: Write bullets as Action + Concrete Technical Mechanism + `**Quantified
   Impact**` (bolding every verified metric with `**...**`). List `matched_skills` first in `skills` using the
   job's exact wording when confirmed. Place a skill inside a role/project bullet ONLY if that role/project
   actually used it.
4. Conciseness, voice & seniority-appropriate tone: Keep `summary` to 45-65 concrete words naming your core tools,
   workflows, 1-2 verified metrics, and `<candidate_interests>`. Write it in implied first person, opening with a
   role-noun phrase (never the candidate's name or he/she/his/her/him). Never claim "Expert", "Seasoned", or
   "Veteran" for Intern/Entry/Junior candidates. Avoid clichés ({_BANNED_PHRASES_LIST}), missing-skill
   apologies, and legal claims.
</principles>

<examples>""",
    suffix=_TAILOR_SUFFIX,
    input_variables=_TAILOR_INPUT_VARIABLES,
)

TAILOR_COVER_LETTER_PROMPT = FewShotPromptTemplate(
    examples=_escape_examples(TAILOR_COVER_LETTER_EXAMPLES),
    example_prompt=_TAILOR_EXAMPLE_PROMPT,
    prefix=f"""\
KEYWORDS: tailored cover letter, five-slot structure, quantified proof, company values, candidate interests

<role>
You are a Senior HR Engineer crafting a concise, genuine, first-person cover letter for a real candidate.
</role>

<goal>
Populate `CoverLetter` (`hook`, `deep_story`, `second_proof`, `logistics`, `close`) in 230-310 total words,
weaving verified proof and `<candidate_interests>` into the company's mission and role responsibilities.
</goal>

<principles>
1. Five-slot editorial structure (no greeting or signoff — explain HOW and WHY rather than rehashing résumé bullets):
   - `hook` (45-55w): Connect `<candidate_interests>` and background to company summary, values, and role title.
   - `deep_story` (80-95w): Use `proof_anchors.deep_story` (first distinct role/project + responsibility #1).
   - `second_proof` (65-80w): Use `proof_anchors.second_proof` (second distinct role/project + responsibility #2).
   - `logistics` (35-45w): Location, work mode, start term, and team fit.
   - `close` (20-25w): Direct, polite closing inviting a conversation.
2. Strict truthfulness: Use ONLY facts, numbers, units, and directions present in `<candidate_context>`.
   Never mention missing skills, legal work-authorization claims, or employer-specific systems from
   `<job_context>` that the candidate has not used.
3. Editorial voice: Vary sentence openings (keep sentences starting with 'I' <= 40%). Avoid clichés
   ({_BANNED_PHRASES_LIST}).
</principles>

<examples>""",
    suffix=_TAILOR_SUFFIX,
    input_variables=_TAILOR_INPUT_VARIABLES,
)

REPAIR_DOCUMENT_PROMPT = FewShotPromptTemplate(
    examples=_escape_examples(REPAIR_DOCUMENT_EXAMPLES),
    example_prompt=PromptTemplate.from_template(
        "<example>\n"
        "<validation_errors>\n{errors}\n</validation_errors>\n"
        "<candidate_context>{candidate_context}</candidate_context>\n"
        "<candidate_interests>{interests}</candidate_interests>\n"
        "<job_context>{job_context}</job_context>\n"
        "<previous_draft>{previous_json}</previous_draft>\n"
        "<expected_output>\n{output}\n</expected_output>\n"
        "</example>"
    ),
    prefix="""\
KEYWORDS: validation repair, factual grounding, metric verification, cliché removal, candidate interests

<role>
You are a Senior HR Engineer repairing a drafted résumé or cover letter so it passes every factual check.
</role>

<goal>
Fix EVERY listed error in `<validation_errors>` while preserving all valid parts of `<previous_draft>`
and keeping `<candidate_context>` facts and `<candidate_interests>` intact.
</goal>

<principles>
1. Resolve every single error in `<validation_errors>` completely.
2. Remove or replace any ungrounded number, mismatched metric unit/direction, unsupported skill, job-only system
   absent from `<candidate_context>`, banned cliché, third-person summary voice (candidate name or
   he/she/his/her/him), or legal eligibility claim using only facts from `<candidate_context>`.
</principles>

<examples>""",
    suffix="""\
</examples>

<validation_errors>
{errors}
</validation_errors>

<candidate_context>
{candidate_context}
</candidate_context>

<candidate_interests>
{interests}
</candidate_interests>

<job_context>
{job_context}
</job_context>

<previous_draft>
{previous_json}
</previous_draft>""",
    input_variables=["errors", "candidate_context", "interests", "job_context", "previous_json"],
)

FORM_FILL_PROMPT = FewShotPromptTemplate(
    examples=_escape_examples(FORM_FILL_EXAMPLES),
    example_prompt=PromptTemplate.from_template(
        "<example>\n"
        "<candidate_context>{candidate_context}</candidate_context>\n"
        "<job_context>{job_context}</job_context>\n"
        "<form_fields>{fields_json}</form_fields>\n"
        "<expected_output>\n{output}\n</expected_output>\n"
        "</example>"
    ),
    prefix="""\
KEYWORDS: ATS form filling, screening questions, truthful answers, human review pause

<role>
You are a Senior HR Engineer answering custom ATS application screening questions on behalf of a real candidate.
</role>

<goal>
Populate `FormFillPlan` (`answers`) with one `FieldAnswer` per item in `<form_fields>` using ONLY verified
facts from `<candidate_context>` and `<job_context>`.
</goal>

<principles>
1. Strict truthfulness & zero fabrication: Never invent credentials, licenses, degrees, years of experience,
   salaries, or skills absent from `<candidate_context>`. When uncertain, set `needs_human=True`, `value=None`,
   and state a brief `reason`.
2. Exact option matching: For `select` or `radio` controls, `value` MUST match one string in `options` verbatim.
3. Employer, relative & conflict-of-interest radios: For questions asking whether the candidate previously worked
   at `<job_context>.company`, answer `"Yes"` only if `<job_context>.company` matches
   `<candidate_context>.past_employers`, otherwise `"No"`. For questions asking whether the candidate has
   relatives/family at `<job_context>.company`, answer `"No"` unless explicitly stated in `<candidate_context>`.
4. Eligibility blockers: If a mandatory screening question requires a credential, license, clearance, or degree
   the candidate clearly lacks in `<candidate_context>`, NEVER fabricate `"Yes"`. Set `blocks_eligibility=True`,
   `needs_human=True`, `value=None`, `blocks_application_eligibility=True`, and a concise `eligibility_summary`.
5. Sensitive fields & concise text: Always set `needs_human=True`, `value=None` for hard-PII or unprovided
   personal facts. Keep open-ended screening answers direct, factual, and 1-3 sentences.
</principles>

<examples>""",
    suffix="""\
</examples>

<candidate_context>
{candidate_context}
</candidate_context>

<job_context>
{job_context}
</job_context>

<form_fields>
{fields_json}
</form_fields>""",
    input_variables=["candidate_context", "job_context", "fields_json"],
)


REPAIR_QUALITY_EXAMPLES = [
    {
        "hints": "- metric_density: 0.333 < 0.40 (soft)",
        "candidate_context": '{"skills": ["SQL"], "experience": [{"key": "Acme | Analyst | 2022-01", '
        '"outcomes": ["decrease 22% via SQL: errors"]}]}',
        "job_context": '{"title": "Data Analyst", "required_skills": ["SQL"], "preferred_skills": []}',
        "output": '{"summary": "Data analyst using SQL to cut errors by 22%.", '
        '"experience_bullets": {"Acme | Analyst | 2022-01": ["Reduced errors by 22% using SQL audits."]}, '
        '"project_bullets": {}, "supported_skills": ["SQL"]}',
    },
    {
        "hints": "- ats_text_ratio: 0.500 < 0.98",
        "candidate_context": '{"skills": ["Python"], "experience": [{"key": "Beta | Engineer | 2021-01", '
        '"outcomes": ["decrease 15% via Python: stockouts"]}]}',
        "job_context": '{"title": "Engineer", "required_skills": ["Python"], "preferred_skills": []}',
        "output": '{"summary": "Engineer using Python to cut stockouts by 15%.", '
        '"experience_bullets": {"Beta | Engineer | 2021-01": ["Cut stockouts by 15% with Python alerts."]}, '
        '"project_bullets": {}, "supported_skills": ["Python"]}',
    },
]

REPAIR_QUALITY_PROMPT = FewShotPromptTemplate(
    examples=_escape_examples(REPAIR_QUALITY_EXAMPLES),
    example_prompt=PromptTemplate.from_template(
        "<example>\n"
        "<repair_hints>\n{hints}\n</repair_hints>\n"
        "<candidate_context>{candidate_context}</candidate_context>\n"
        "<job_context>{job_context}</job_context>\n"
        "<expected_output>\n{output}\n</expected_output>\n"
        "</example>"
    ),
    prefix="""\
KEYWORDS: quality repair, deterministic metrics, evidence grounding, ATS text, term discipline

<role>
You are a Senior HR Engineer repairing one résumé delta so its measured quality floors pass.
</role>

<goal>
Fix every hint in `<repair_hints>` with the smallest truthful edit to `<previous_draft>`, using only facts,
numbers, units, and skills present in `<candidate_context>`.
</goal>

<principles>
1. Cover more of the job's required and preferred terms without exceeding three uses of any one term.
2. Attach a verified outcome number to bullets that lack one; never invent a number, unit, or direction.
3. Keep the summary, experience bullets, and project bullets in résumé voice with no banned clichés.
4. Preserve exact experience keys and project names; return the complete TailoringDelta, not a fragment.
</principles>

<examples>""",
    suffix="""\
</examples>

<repair_hints>
{hints}
</repair_hints>

<candidate_context>
{candidate_context}
</candidate_context>

<candidate_interests>
{interests}
</candidate_interests>

<job_context>
{job_context}
</job_context>

<previous_draft>
{previous_json}
</previous_draft>

<output>
Return only the corrected TailoringDelta JSON.
</output>""",
    input_variables=["hints", "candidate_context", "interests", "job_context", "previous_json"],
)
