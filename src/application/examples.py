"""Validated, compact synthetic few-shot examples for LangChain FewShotPromptTemplate."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

from domain.application import FieldAnswer, FormField, FormFillPlan
from domain.candidate import (
    Candidate,
    Certification,
    Education,
    Experience,
    Location,
    Outcome,
    Project,
    Skill,
    SocialLink,
)
from domain.job import Compensation, Job
from domain.matching import MatchReport
from domain.search import SearchQuery
from domain.tailoring import CoverLetter, TailoredResume


def _strip_runtime_skill_fields(node: Any) -> Any:
    """Recursively strip runtime-only Skill field (`status`) to match Ollama schema."""
    if isinstance(node, dict):
        if set(node.keys()) == {"name", "status"}:
            return {"name": node["name"]}
        return {k: _strip_runtime_skill_fields(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_strip_runtime_skill_fields(item) for item in node]
    return node


def serialize_for_ollama(model: BaseModel) -> str:
    """Serialize a domain Pydantic model to compact JSON matching Ollama's strict schema."""
    data = _strip_runtime_skill_fields(model.model_dump(mode="json"))
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


_SAMPLE_CANDIDATE = Candidate(
    first_name="Alex",
    last_name="Rivera",
    seniority="Mid",
    location=Location(
        street_number=742,
        street_name="Maple Ave",
        apartment="Apt 4B",
        city="Calgary",
        province="AB",
        country_code="CA",
        postal_code="T2P 1J9",
    ),
    social_links=[SocialLink(link="https://example.test/profile", website_name="Portfolio", purpose="Profile")],
    experience=[
        Experience(
            company="NorthStar Logistics",
            title="Operations Analyst",
            employment_type="Full-time",
            start="2023-03",
            end="Present",
            location="Calgary, AB",
            skills=[Skill(name="SQL"), Skill(name="Cycle Counting"), Skill(name="Python")],
            outcomes=[
                Outcome(
                    numeric=22,
                    change_type="decrease",
                    skill="Cycle Counting",
                    evaluation_type="%",
                    process="Redesigned cycle counting audits to reduce warehouse picking errors",
                )
            ],
            key_takeaways=[
                "Built weekly SQL inventory dashboards tracking 4 regional hubs.",
                "Redesigned cycle counting audits, reducing picking errors by 22%.",
            ],
        )
    ],
    projects=[
        Project(
            name="Demand Forecast Workbook",
            link="https://example.test/forecast-wb",
            skills=[Skill(name="Python"), Skill(name="Forecasting")],
            outcomes=[
                Outcome(
                    numeric=15,
                    change_type="decrease",
                    skill="Python",
                    evaluation_type="%",
                    process="Automated seasonal reorder alerts to cut stockouts",
                )
            ],
            key_takeaways=["Automated reorder alerts in Python, cutting stockouts by 15%."],
        )
    ],
    education=[
        Education(
            school="University of Calgary",
            level="Bachelor",
            degree="Bachelor of Commerce",
            field_of_study="Supply Chain Management",
            start="2018",
            end="2022",
        )
    ],
    skills=[Skill(name="Excel")],
    certifications=[
        Certification(
            name="Lean Six Sigma Green Belt",
            date_achieved="2024",
            description="Process improvement certification focused on defect reduction.",
        )
    ],
    languages=["English"],
    interests=["supply chain analytics", "process reliability"],
)

_SAMPLE_JOB = Job(
    title="Supply Chain Operations Analyst",
    company="Prairie Freight Co.",
    seniority="Mid",
    employment_type="Full-time",
    work_mode="Hybrid",
    is_remote=False,
    location=Location(city="Calgary", province="AB", country_code="CA"),
    compensation=Compensation(minimum=78000, maximum=90000, currency="CAD", interval="yearly"),
    required_skills=["SQL", "Cycle Counting", "Python"],
    preferred_skills=["Forecasting", "Lean Six Sigma"],
    min_years_experience=2.0,
    education_required="Bachelor",
    education_fields=["Supply Chain Management", "Business"],
    certifications=["Lean Six Sigma Green Belt"],
    alternative_qualifications=["Lean Six Sigma Green Belt or CPIM certification"],
    languages=["English"],
    company_summary="Prairie Freight Co. operates temperature-controlled freight distribution across Western Canada.",
    company_values=["operational accuracy", "data-driven decisions"],
    responsibilities=[
        "Build SQL reporting to monitor fulfillment accuracy across regional depots.",
        "Lead root-cause inventory audits to lower picking error rates.",
    ],
    job_url="https://example.test/jobs/supply-chain-analyst",
)

_SAMPLE_MATCH = MatchReport(
    score=90,
    decision="apply",
    matched_skills=["SQL", "Cycle Counting", "Python", "Forecasting"],
    missing_required=[],
    reasons=["Matched 3/3 required skills."],
)

_SAMPLE_TAILORED_RESUME = TailoredResume(
    headline="Operations Analyst | SQL, Python & Inventory Accuracy",
    summary=(
        "Operations Analyst focused on supply chain analytics and process reliability. "
        "Builds SQL dashboards and Python forecasting workflows across multi-hub logistics networks, "
        "cutting picking errors by **22%** and seasonal stockouts by **15%**."
    ),
    skills=["SQL", "Cycle Counting", "Python", "Forecasting", "Excel"],
    experience_bullets={
        "NorthStar Logistics | Operations Analyst | 2023-03": [
            "Built weekly SQL inventory dashboards monitoring fulfillment accuracy across **4** regional hubs.",
            "Redesigned cycle counting audits across depot teams, reducing warehouse picking errors by **22%**.",
            "Automated discrepancy checks in Python to surface count variances before daily shipment cutoffs.",
        ]
    },
    project_bullets={
        "Demand Forecast Workbook": [
            "Automated seasonal reorder alerts in Python and Forecasting models, decreasing stockouts by **15%**.",
            "Structured SKU-level safety-stock thresholds to eliminate manual spreadsheet tracking for planners.",
        ]
    },
)

_SAMPLE_COVER_LETTER = CoverLetter(
    hook=(
        "Prairie Freight Co.'s temperature-controlled network across Western Canada reflects the exact mix of "
        "supply chain analytics and process reliability that has shaped my work in Calgary. Supporting regional "
        "depots with SQL and Python reporting is where my operations background delivers the clearest value."
    ),
    deep_story=(
        "At NorthStar Logistics, recurring variance across 4 regional hubs traced back to inconsistent cycle "
        "counting schedules. Redesigning those audit workflows reduced warehouse picking errors by 22%, while "
        "weekly SQL inventory dashboards gave depot leads visibility before shipment cutoffs. That balance of "
        "root-cause investigation and reliable operational reporting fits Prairie Freight Co.'s focus on "
        "fulfillment accuracy across regional depots."
    ),
    second_proof=(
        "To prevent seasonal inventory gaps upstream, the Demand Forecast Workbook automated reorder alerts in "
        "Python and cut stockouts by 15%. Combined with Lean Six Sigma Green Belt defect-reduction methods and "
        "a Bachelor of Commerce in Supply Chain Management, those tools help freight planners make faster, "
        "data-driven decisions without manual spreadsheet bottlenecks."
    ),
    logistics=(
        "Living in Calgary, Alberta makes a hybrid schedule straightforward, enabling close collaboration with "
        "both warehouse leads and regional planners from day one."
    ),
    close=(
        "Thank you for your time and consideration. A brief conversation about how this operations analytics "
        "background can support Prairie Freight Co. would be welcome."
    ),
)

_SAMPLE_CANDIDATE_CONTEXT = json.dumps(
    {
        "skills": ["SQL", "Cycle Counting", "Python", "Forecasting", "Excel"],
        "experience": [
            {
                "key": "NorthStar Logistics | Operations Analyst | 2023-03",
                "outcomes": ["decrease 22% via Cycle Counting: Redesigned cycle counting audits"],
                "takeaways": ["Built weekly SQL inventory dashboards tracking 4 regional hubs."],
            }
        ],
        "projects": [
            {
                "name": "Demand Forecast Workbook",
                "outcomes": ["decrease 15% via Python: Automated seasonal reorder alerts"],
                "takeaways": ["Automated reorder alerts in Python, cutting stockouts by 15%."],
            }
        ],
    },
    ensure_ascii=False,
)

_SAMPLE_JOB_CONTEXT = json.dumps(
    {
        "title": _SAMPLE_JOB.title,
        "company": _SAMPLE_JOB.company,
        "required_skills": _SAMPLE_JOB.required_skills,
        "responsibilities": _SAMPLE_JOB.responsibilities,
    },
    ensure_ascii=False,
)

RESUME_EXTRACTION_EXAMPLES: list[dict[str, str]] = [
    {
        "current_date": "2026-11-24",
        "resume_text": (
            "Alex Rivera | 742 Maple Ave, Apt 4B, Calgary, AB T2P 1J9\n"
            "Interests: supply chain analytics, process reliability\n"
            "EXPERIENCE: Operations Analyst, NorthStar Logistics (2023-03 - Present, Calgary, AB)\n"
            "- Built SQL dashboards for 4 hubs; redesigned cycle counting audits cutting picking errors 22% (Python).\n"
            "PROJECTS: Demand Forecast Workbook (Python, Forecasting) - Reorder alerts cutting stockouts 15%.\n"
            "EDUCATION: Bachelor of Commerce, Supply Chain Management, University of Calgary (2018-2022)\n"
            "SKILLS: Excel | CERTS: Lean Six Sigma Green Belt (2024) - Defect reduction | LANGUAGES: English"
        ),
        "links": '["https://example.test/profile", "https://example.test/forecast-wb"]',
        "output": serialize_for_ollama(_SAMPLE_CANDIDATE),
    }
]

JOB_EXTRACTION_EXAMPLES: list[dict[str, str]] = [
    {
        "current_date": "2026-11-24",
        "job_url": "https://example.test/jobs/supply-chain-analyst",
        "job_text": (
            "Title: Supply Chain Operations Analyst | Company: Prairie Freight Co. | Calgary, AB (Hybrid)\n"
            "Salary: $78,000-$90,000 CAD/year | Full-time\n"
            "About: Freight distribution across Western Canada valuing operational accuracy & data-driven decisions.\n"
            "Responsibilities: Build SQL reporting for fulfillment; lead audits to lower picking error rates.\n"
            "Requirements: 2+ yrs exp, Bachelor in Supply Chain or Business, SQL, Cycle Counting, Python, English, "
            "Lean Six Sigma Green Belt or CPIM certification. Nice to have: Forecasting."
        ),
        "output": serialize_for_ollama(_SAMPLE_JOB),
    }
]

_SAMPLE_DEFAULTS = '{"latest_title":"Operations Analyst","seniority":"Mid","city":"Calgary","country_code":"CA"}'

SEARCH_QUERY_EXAMPLES: list[dict[str, str]] = [
    {
        "candidate_defaults": _SAMPLE_DEFAULTS,
        "query": "Registered Nurse in Vancouver",
        "output": serialize_for_ollama(
            SearchQuery(
                role="Registered Nurse",
                domain_keywords=["RN", "Nursing", "Patient Care", "Acute Care", "Clinical"],
                location="Vancouver",
                country_code="CA",
                seniority="Mid",
                is_remote=False,
            )
        ),
    },
    {
        "candidate_defaults": _SAMPLE_DEFAULTS,
        "query": "Apprentice Electrician in Edmonton",
        "output": serialize_for_ollama(
            SearchQuery(
                role="Electrician",
                domain_keywords=["Electrical", "Wiring", "Conduit", "Commercial Electrical", "Construction"],
                location="Edmonton",
                country_code="CA",
                seniority="Junior",
                is_remote=False,
            )
        ),
    },
    {
        "candidate_defaults": _SAMPLE_DEFAULTS,
        "query": "Find remote roles for me",
        "output": serialize_for_ollama(
            SearchQuery(
                role="Operations Analyst",
                domain_keywords=["Operations", "Supply Chain", "Inventory", "Logistics", "SQL"],
                location="Calgary",
                country_code="CA",
                seniority="Mid",
                is_remote=True,
            )
        ),
    },
]

TAILOR_RESUME_EXAMPLES: list[dict[str, str]] = [
    {
        "candidate_context": _SAMPLE_CANDIDATE_CONTEXT,
        "interests": "supply chain analytics, process reliability",
        "job_context": _SAMPLE_JOB_CONTEXT,
        "match_json": _SAMPLE_MATCH.model_dump_json(),
        "output": serialize_for_ollama(_SAMPLE_TAILORED_RESUME),
    }
]

TAILOR_COVER_LETTER_EXAMPLES: list[dict[str, str]] = [
    {
        "candidate_context": _SAMPLE_CANDIDATE_CONTEXT,
        "interests": "supply chain analytics, process reliability",
        "job_context": json.dumps(
            {
                "title": _SAMPLE_JOB.title,
                "company": _SAMPLE_JOB.company,
                "location": "Calgary, AB",
                "work_mode": "Hybrid",
                "company_summary": _SAMPLE_JOB.company_summary,
                "company_values": _SAMPLE_JOB.company_values,
                "responsibilities": _SAMPLE_JOB.responsibilities,
            },
            ensure_ascii=False,
        ),
        "match_json": _SAMPLE_MATCH.model_dump_json(),
        "output": serialize_for_ollama(_SAMPLE_COVER_LETTER),
    }
]

REPAIR_DOCUMENT_EXAMPLES: list[dict[str, str]] = [
    {
        "errors": "- Resume contains number absent from Candidate: 40\n- Resume contains banned phrase: 'passionate'",
        "candidate_context": _SAMPLE_CANDIDATE_CONTEXT,
        "interests": "supply chain analytics, process reliability",
        "job_context": _SAMPLE_JOB_CONTEXT,
        "previous_json": serialize_for_ollama(
            _SAMPLE_TAILORED_RESUME.model_copy(
                update={"summary": "Passionate Operations Analyst who boosted efficiency by 40% using SQL and Python."}
            )
        ),
        "output": serialize_for_ollama(_SAMPLE_TAILORED_RESUME),
    }
]

FORM_FILL_EXAMPLES: list[dict[str, str]] = [
    {
        "candidate_context": _SAMPLE_CANDIDATE_CONTEXT,
        "job_context": _SAMPLE_JOB_CONTEXT,
        "fields_json": json.dumps(
            [
                FormField(
                    selector="#q_sql",
                    label="Do you have hands-on SQL experience?",
                    field_type="radio",
                    options=["Yes", "No"],
                    required=True,
                ).model_dump(),
                FormField(
                    selector="#q_rel",
                    label="Do you have any relatives currently employed by Prairie Freight Co.?",
                    field_type="radio",
                    options=["Yes", "No"],
                    required=True,
                ).model_dump(),
                FormField(
                    selector="#q_cpa",
                    label="Do you hold an active CPA license required for this role?",
                    field_type="radio",
                    options=["Yes", "No"],
                    required=True,
                ).model_dump(),
            ],
            ensure_ascii=False,
        ),
        "output": serialize_for_ollama(
            FormFillPlan(
                answers=[
                    FieldAnswer(selector="#q_sql", value="Yes", needs_human=False),
                    FieldAnswer(selector="#q_rel", value="No", needs_human=False),
                    FieldAnswer(
                        selector="#q_cpa",
                        value=None,
                        needs_human=True,
                        blocks_eligibility=True,
                        reason="Candidate profile does not hold an active CPA license.",
                    ),
                ],
                blocks_application_eligibility=True,
                eligibility_summary="Requires an active CPA license not present in candidate profile.",
            )
        ),
    }
]
