"""Seeded synthetic corpus for stage 16: layouts and shapes only, no real posting or résumé text."""

from __future__ import annotations

from dataclasses import dataclass
from random import Random
from typing import Any

SKILLS = (
    "Python", "Java", "Go", "Rust", "Kotlin", "Ruby", "PHP", "Scala", "TypeScript", "SQL", "PostgreSQL", "MySQL",
    "MongoDB", "Redis", "Kafka", "RabbitMQ", "Docker", "Kubernetes", "Terraform", "Ansible", "AWS", "GCP", "Azure",
    "React", "Vue", "Angular", "Django", "Flask", "FastAPI", "Spring", "GraphQL", "Jenkins", "Linux", "Celery",
)  # fmt: skip
_ALTERNATIVES = (
    ("Experience with {0}, {1} or {2}", 3), ("Frameworks such as {0}, {1}", 2),
    ("At least one of: {0}, {1}, {2}", 3), ("Proficiency in {0} or {1}", 2),
)  # fmt: skip
_COMPOUND = {  # résumé skills-section item -> the skills it must become
    "Git/GitHub": ("Git", "GitHub"), "HTML/CSS": ("HTML", "CSS"), "CI/CD": ("CI/CD",), "UI/UX": ("UI/UX",),
    "SQL and NoSQL": ("SQL", "NoSQL"), "Docker (Compose)": ("Docker", "Compose"),
}  # fmt: skip
_BULLETS = (
    ("Automated releases with GitHub Actions and CI/CD", ("GitHub Actions", "CI/CD")),
    ("Designed REST services and used dependency injection", ("REST", "dependency injection")),
    ("Wrote contract tests and ran load tests with Locust", ("contract tests", "Locust")),
)


@dataclass(frozen=True)
class Posting:
    key: str
    text: str
    answers: tuple[object, ...]  # recorded model answers: the first, then the one a retry gets
    any_of: tuple[tuple[str, ...], ...]  # expected alternatives groups
    requirements: tuple[str, ...] = ()  # gold qualification lines
    duties: tuple[str, ...] = ()  # gold duty lines
    non_skill_requirements: tuple[tuple[str, ...], ...] = ()  # gold alternatives of non-skill items
    split: str | None = None  # None: split by index parity; set: the split the case always lands in
    forbidden_requirements: tuple[str, ...] = ()
    recalled_skills: tuple[str, ...] = ()
    posting_country: str = ""
    expected_countries: tuple[str, ...] = ()
    expected_sponsorship: str | None = None


@dataclass(frozen=True)
class Resume:
    key: str
    text: str
    answer: dict[str, object]
    section: tuple[str, ...]  # every skill the skills section lists (compounds split)
    bullets: tuple[str, ...]  # skills named only in bullets
    split: str | None = None
    forbidden_skills: tuple[str, ...] = ()
    expected_skills: tuple[str, ...] = ()
    expected_categories: tuple[tuple[str, str], ...] = ()
    expected_positions: tuple[tuple[str, str, str | None], ...] = ()
    expected_education: tuple[tuple[str, str | None, str | None], ...] = ()
    expected_credentials: tuple[tuple[str, str | None], ...] = ()
    expected_project_highlights: tuple[tuple[str, str], ...] = ()
    expected_project_tech_stacks: tuple[tuple[str, str], ...] = ()
    expected_header_location: tuple[str, str] | None = None
    bloated_answer: dict[str, object] | None = None


@dataclass(frozen=True)
class Corpus:
    postings: tuple[Posting, ...]
    resumes: tuple[Resume, ...]


def _posting(i: int, rng: Random) -> Posting:
    s = rng.sample(SKILLS, 8)
    template, count = rng.choice(_ALTERNATIVES)
    optional = i % 5 == 0  # the alternatives sit in a nice-to-have line
    alternatives = template.format(*s)
    if optional:
        alternatives = "Nice to have: " + alternatives[0].lower() + alternatives[1:]
    prefix = "- " if i % 2 == 0 else ""
    lines = [
        prefix + t
        for t in (alternatives, f"4+ years of {s[3]}", f"Strong knowledge of {s[4]} and {s[5]}", f"{s[6]} is a plus")
    ]
    head = [f"Role JOB-{i:04d}", f"Company Acme {i}"]
    if i % 3:
        about = ["About us", f"Acme {i} builds tools.", "Requirements"]
        text = [*head, *about, *lines, "Responsibilities", "Build services."]
    else:
        text = [*head, *lines]
    alternatives_group = s[:count]
    required: list[dict[str, object]] = [{"name": s[3], "min_years": 4}, {"name": s[4]}, {"name": s[5]}]
    preferred = [s[6]]
    if optional:
        preferred.extend(alternatives_group)
    else:
        required.extend({"name": n} for n in alternatives_group)
    answer: dict[str, object] = {
        "min_years": 4, "required_skills": required, "preferred_skills": preferred,
    }  # fmt: skip
    if i % 13 == 6:  # one invalid skill item among valid ones
        required.append({"name": "  "})
    answers: tuple[object, ...] = (answer,)
    if i % 100 in (24, 75):  # an unusable first answer: only a retry recovers
        answers = ({"required_skills": "none", "title": 5}, answer)
    return Posting(f"JOB-{i:04d}", "\n".join(text), answers, (tuple(alternatives_group),))


def _long_headingless(i: int) -> Posting:
    """A 2,400+ char JD with no headings and the signal lines last: they must survive the unlabeled cap."""
    prose = [f"Our example team {i} ships synthetic tools for example clients and values calm work."] * 30
    lines = [f"Role JOB-{i:04d}", f"Company Acme {i}", *prose, "Experience with Python or Go", "4+ years of Rust"]
    required = [{"name": "Rust", "min_years": 4}, {"name": "Python"}, {"name": "Go"}]
    answer = {"min_years": 4, "required_skills": required, "preferred_skills": []}
    return Posting(f"JOB-{i:04d}", "\n".join(lines), (answer,), (("Python", "Go"),))


def _v7_cases(first: int) -> tuple[Posting, ...]:
    """Seven synthetic held-out cases for the v7 lines, duties, alternatives, preferred, generic and domain rules."""

    def case(
        n: int,
        body: list[str],
        answer: dict[str, object],
        *,
        requirements: tuple[str, ...] = (),
        duties: tuple[str, ...] = (),
        non_skill_requirements: tuple[tuple[str, ...], ...] = (),
    ) -> Posting:
        key = f"JOB-{first + n:04d}"
        at = max(i for i, t in enumerate(body) if t in ("Qualifications", "Requirements")) + 1
        body = [*body[:at], alternatives, *body[at:]]  # every posting carries one alternatives group
        names = [s["name"] for s in answer["required_skills"]]  # type: ignore[attr-defined]
        extra = [{"name": n} for n in ("Ruby", "Scala", "Rust") if n not in names]
        answer = answer | {"required_skills": [*answer["required_skills"], *extra]}  # type: ignore[misc]
        text = "\n".join([f"Role {key}", f"Company Acme {first + n}", *body])
        return Posting(
            key, text, (answer,), (("Ruby", "Scala", "Rust"),),
            requirements=requirements, duties=duties, non_skill_requirements=non_skill_requirements, split="held-out",
        )  # fmt: skip

    alternatives = "- Experience with Ruby, Scala or Rust"

    skill_free = ["- Portfolio of shipped data products", "- Comfortable with Excel/Tableau dashboards"]
    skill_free.append("- Bachelor's degree or two years of experience")
    degree = "Degree in CS, or up to two years of experience, or self-taught with a portfolio"
    domain = "Experience in the Financial Service industry"
    return (
        case(0, ["Qualifications", *skill_free, "- 3+ years of SQL"],
             {"min_years": 3, "required_skills": [{"name": "SQL", "min_years": 3}]},
             requirements=(*skill_free, "- 3+ years of SQL")),
        case(1, ["Responsibilities", "- Build dashboards in Looker", "- Review pull requests", "- Mentor juniors",
                 "Requirements", "- 3+ years of Python"],
             {"min_years": 3, "required_skills": [{"name": "Python", "min_years": 3}, {"name": "Looker"}]},
             requirements=("- 3+ years of Python",),
             duties=("- Build dashboards in Looker", "- Review pull requests", "- Mentor juniors")),
        case(2, ["Qualifications", degree, "- Strong knowledge of Python"],
             {"required_skills": [{"name": "Python"}], "non_skill_requirements": [
                 {"kind": "degree", "line": degree,
                  "any_of": ["Degree in CS", "up to two years of experience", "self-taught with a portfolio"]}]},
             requirements=(degree, "- Strong knowledge of Python"),
             non_skill_requirements=(
                 ("Degree in CS", "up to two years of experience", "self-taught with a portfolio"),
             )),
        case(3, ["Qualifications", "- Strong knowledge of Python", "Bonus points if you have: Azure, AWS"],
             {"required_skills": [{"name": "Python"}, {"name": "Azure"}, {"name": "AWS"}],
              "preferred_lines": ["Bonus points if you have: Azure, AWS"]},
             requirements=("- Strong knowledge of Python", "Bonus points if you have: Azure, AWS")),
        case(4, ["Qualifications", "- Strong knowledge of Python and SQL"],
             {"required_skills": [{"name": "Python"}, {"name": "SQL"}, {"name": "Applications Development"}],
              "preferred_skills": ["Programming languages"]},
             requirements=("- Strong knowledge of Python and SQL",)),
        case(5, ["Qualifications", domain, "- Strong knowledge of SQL"],
             {"required_skills": [{"name": "SQL"}, {"name": "Financial Service industry"}]},
             requirements=(domain, "- Strong knowledge of SQL")),
        case(6, ["Company Description", "Acme builds example tools for example clients.", "Job Summary",
                 "You will join a small team and own the reporting stack.", "Qualifications",
                 "- Strong knowledge of Python"],
             {"required_skills": [{"name": "Python"}]},
             requirements=("- Strong knowledge of Python",)),
    )  # fmt: skip


def _v8_cases(first: int) -> tuple[Posting, ...]:
    """Eight synthetic tuning and held-out cases for v8 footers, recall, country fallback, and sponsorship."""
    alternatives = "- Experience with Ruby, Scala or Rust"

    def case(n: int, split: str, body: list[str], answer: dict[str, object], **spec: Any) -> Posting:
        key = f"JOB-{first + n:04d}"
        at = max(i for i, t in enumerate(body) if t in ("Qualifications", "Requirements")) + 1
        body = [*body[:at], alternatives, *body[at:]]
        names = [s["name"] for s in answer["required_skills"]]  # type: ignore[attr-defined]
        extra = [{"name": name} for name in ("Ruby", "Scala", "Rust") if name not in names]
        merged = answer | {"required_skills": [*answer["required_skills"], *extra]}  # type: ignore[misc]
        text = "\n".join([f"Role {key}", f"Company Acme {first + n}", *body])
        return Posting(key, text, (merged,), (("Ruby", "Scala", "Rust"),), split=split, **spec)

    return (
        case(0, "tuning",
             ["Requirements", "- 3+ years of Python", "Job Family Group: Engineering", "Time Type: Full time"],
             {"min_years": 3, "required_skills": [{"name": "Python", "min_years": 3}]},
             requirements=("- 3+ years of Python",),
             forbidden_requirements=("Job Family Group: Engineering", "Time Type: Full time")),
        case(1, "held-out",
             ["Qualifications", "- Strong knowledge of SQL",
              "- Job Family Group: Data Platform", "- Time Type: Regular"],
             {"required_skills": [{"name": "SQL"}]},
             requirements=("- Strong knowledge of SQL",),
             forbidden_requirements=("Job Family Group: Data Platform", "Time Type: Regular")),
        case(2, "tuning",
             ["Requirements", "- Build CI/CD pipelines and tune RDBMS schemas", "- Strong knowledge of Python"],
             {"required_skills": [{"name": "Python"}]},
             requirements=("- Build CI/CD pipelines and tune RDBMS schemas", "- Strong knowledge of Python"),
             recalled_skills=("CI/CD", "RDBMS")),
        case(3, "held-out",
             ["Qualifications", "- Lead API development in a Scrum team", "- Strong knowledge of Go"],
             {"required_skills": [{"name": "Go"}]},
             requirements=("- Lead API development in a Scrum team", "- Strong knowledge of Go"),
             recalled_skills=("API development", "Scrum")),
        case(4, "tuning",
             ["Requirements", "- 2+ years of SQL"],
             {"countries": [], "min_years": 2, "required_skills": [{"name": "SQL", "min_years": 2}]},
             requirements=("- 2+ years of SQL",),
             posting_country="CA", expected_countries=("CA",)),
        case(5, "held-out",
             ["Qualifications", "- 4+ years of Java"],
             {"countries": [], "min_years": 4, "required_skills": [{"name": "Java", "min_years": 4}]},
             requirements=("- 4+ years of Java",),
             posting_country="CA", expected_countries=("CA",)),
        case(6, "held-out",
             ["Requirements", "- 3+ years of Python", "- We are unable to sponsor work visas for this role."],
             {"sponsorship": "not_offered", "min_years": 3, "required_skills": [{"name": "Python", "min_years": 3}]},
             requirements=("- 3+ years of Python", "- We are unable to sponsor work visas for this role."),
             expected_sponsorship="not_offered"),
        case(7, "held-out",
             ["Requirements", "- 3+ years of Go", "- Visa sponsorship is available for qualified candidates."],
             {"sponsorship": "not_offered", "min_years": 3, "required_skills": [{"name": "Go", "min_years": 3}]},
             requirements=("- 3+ years of Go",),
             expected_sponsorship="unknown"),
    )  # fmt: skip


def _resume(i: int, rng: Random) -> Resume:
    items = [*rng.sample(SKILLS, 5), *rng.sample(sorted(_COMPOUND), 2)]
    names = tuple(n for item in items for n in _COMPOUND.get(item, (item,)))
    layout = i % 3
    if layout == 0:
        skills = ["Technical Skills", f"Languages: {', '.join(items[:3])}", f"Tools: {', '.join(items[3:])}"]
    elif layout == 1:
        skills = [f"Skills: {'; '.join(items)}"]
    else:
        skills = ["Skills", ", ".join(items)]
    chosen = rng.sample(_BULLETS, 2)
    bullets = tuple(n for _, named in chosen for n in named)
    text = [
        f"Pat Doe {i}", *skills, "Experience", f"Acme {i} - Developer, 2019-01 - Present",
        *(f"- {t}" for t, _ in chosen),
    ]
    answer: dict[str, object] = {
        "first_name": f"Pat{i}",
        "skills": [{"name": n, "source_category": "Skills"} for k, n in enumerate(names) if k % 3 == 0],
        "experience": [
            {
                "company": f"Acme {i}", "title": "Developer", "start_date": "2019-01", "end_date": "Present",
                "skills": list(bullets), "highlights": [t for t, _ in chosen],
            }
        ],
    }  # fmt: skip
    if i % 7 == 3:  # a bad date: loses one field, not the role
        answer["experience"][0]["start_date"] = 2019  # type: ignore[index]
    if i % 5 == 2:  # a blank skill among valid ones
        answer["skills"].append({"name": " "})  # type: ignore[attr-defined]
    return Resume(f"RES-{i:04d}", "\n".join(text), answer, names, bullets)


def _master_cv_full_parity(n: int, split: str) -> Resume:
    """Synthetic Run-3 master-CV parity case covering S38-01..S38-04."""
    key = f"RES-{n:04d}"
    text = "\n".join([
        f"Pat Doe {n}",
        f"Toronto, ON, Canada · github.com/pat{n}/querybridge",
        "SUMMARY",
        "Backend engineer building deterministic offline tooling.",
        "EXPERIENCE",
        "Acme Corp | Ottawa, ON, Canada | 2022-01 - Present",
        "- Built deterministic services using Python and FastAPI.",
        "Northbeam Labs | Montreal, QC | 2019-05 - 2021-12",
        "- Automated ingestion pipelines with SQLite, REST, CI/CD, and GitHub Actions.",
        "PROJECTS",
        "QueryBridge — Local SQL assistant",
        f"2025 · github.com/pat{n}/querybridge",
        "- Built deterministic SQL planner.",
        "Technologies: Python, FastAPI, SQLite",
        "Status: Early-stage prototype",
        "TECHNICAL SKILLS",
        "Languages:\u007f Python, SQL",
        "Data & Analytics\ue000: PostgreSQL, Data",
        "Warehousing/ETL",
        "EDUCATION",
        "State University — B.Sc. in Computer Science (2015-09 – 2019-04)",
        "CREDENTIALS",
        "Azure Fundamentals — Microsoft (2024)",
        "TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT",
        "Workshop Lead — Python Meetup (2023 – Present)",
        "- Mentored developers on FastAPI and PostgreSQL.",
        "Planned Portfolio Development (Not Yet Verified)",
        "- Build RAG service using vector and lexical retrieval in Python.",
        "Current study: GraphRAG",
    ])
    experience_rows: list[dict[str, object]] = [
        {
            "company": "Acme Corp",
            "title": "Senior Developer",
            "start_date": "2022-01",
            "end_date": "Present",
            "skills": ["Python", "FastAPI", "RAG"],
            "highlights": ["Built deterministic services using Python and FastAPI."],
        },
        {
            "company": "Northbeam Labs",
            "title": "Software Developer",
            "location": "Montreal, QC",
            "start_date": "2019-05",
            "end_date": "2021-12",
            "skills": ["SQLite", "REST", "CI/CD", "GitHub Actions"],
            "highlights": ["Automated ingestion pipelines with SQLite, REST, CI/CD, and GitHub Actions."],
        },
    ]
    education_row: dict[str, object] = {
        "institution": "State University",
        "program": "B.Sc. in Computer Science",
        "start_date": "2015-09",
        "end_date": "2019-04",
        "end_date_status": "completed",
    }
    credential_row: dict[str, object] = {"name": "Azure Fundamentals", "date": "2024"}
    answer: dict[str, object] = {
        "complete": True,
        "first_name": "Pat",
        "last_name": f"Doe{n}",
        "location_country": "Canada",
        "professional_summary": "Backend engineer building deterministic offline tooling.",
        "experience": experience_rows,
        "projects": [
            {
                "name": "QueryBridge — Local SQL assistant",
                "skills": ["Python", "FastAPI", "SQLite"],
                "highlights": ["Built deterministic SQL planner."],
                "links": [{"type": "GitHub", "url": f"https://github.com/pat{n}/querybridge"}],
            },
            {
                "name": "Planned Portfolio Development (Not Yet Verified)",
                "skills": ["RAG", "vector and lexical retrieval", "Python"],
            },
        ],
        "skills": [
            {"name": "Python", "source_category": "Languages"},
            {"name": "SQL", "source_category": "Languages"},
            {"name": "RAG", "source_category": "Planned"},
            {"name": "vector and lexical retrieval", "source_category": "Planned"},
            {"name": "GraphRAG", "source_category": "Current study"},
        ],
        "education": [education_row],
        "credentials": [credential_row],
    }
    bloated_answer: dict[str, object] = {
        **answer,
        "middle_name": None,
        "languages": [],
        "interests": [],
        "links": [],
        "experience": [{**entry, "employment_type": None} for entry in experience_rows],
        "projects": [
            {**entry, "description": None, "highlights": entry.get("highlights", []), "links": entry.get("links", [])}
            for entry in answer["projects"]  # type: ignore[attr-defined]
        ],
        "skills": [
            *answer["skills"],  # type: ignore[misc]
            {"name": "FastAPI", "source_category": None},
            {"name": "SQLite", "source_category": None},
            {"name": "REST", "source_category": None},
            {"name": "CI/CD", "source_category": None},
            {"name": "GitHub Actions", "source_category": None},
            {"name": "PostgreSQL", "source_category": None},
            {"name": "Data Warehousing/ETL", "source_category": None},
        ],
        "education": [{**education_row, "credential": None, "location": None, "coursework": None, "skills": None}],
        "credentials": [{**credential_row, "issuer": None, "description": None, "skills": None}],
    }
    return Resume(
        key=key,
        text=text,
        answer=answer,
        section=("Python", "SQL", "PostgreSQL", "Data Warehousing/ETL"),
        bullets=("FastAPI", "SQLite", "REST", "CI/CD", "GitHub Actions"),
        split=split,
        forbidden_skills=("RAG", "vector and lexical retrieval", "GraphRAG"),
        expected_skills=("Python", "SQL", "PostgreSQL", "Data Warehousing/ETL", "FastAPI", "SQLite"),
        expected_categories=(("Python", "Languages"), ("Data Warehousing/ETL", "Data & Analytics")),
        expected_positions=(
            ("Acme Corp", "Senior Developer", "Ottawa, ON"),
            ("Northbeam Labs", "Software Developer", "Montreal, QC"),
            ("Python Meetup", "Workshop Lead", None),
        ),
        expected_education=(("State University", "B.Sc.", "Computer Science"),),
        expected_credentials=(("Azure Fundamentals", "Microsoft"),),
        expected_project_highlights=(("QueryBridge", "Status: Early-stage prototype"),),
        expected_project_tech_stacks=(("QueryBridge", "Python, FastAPI, SQLite"),),
        expected_header_location=("Toronto", "ON"),
        bloated_answer=bloated_answer,
    )


def _master_cv_cpd_parity(n: int, split: str) -> Resume:
    """Synthetic Run-3 CPD study exclusion and remote location backfill case."""
    key = f"RES-{n:04d}"
    text = "\n".join([
        f"Alex Morgan {n}",
        "Vancouver, BC · Canada",
        "EXPERIENCE",
        "Beta Systems — Backend Engineer (2021-01 – 2023-12)",
        "Remote",
        "- Shipped containerized services with Docker and Python.",
        "TECHNICAL SKILLS",
        "Languages: Python, SQL",
        "CONTINUING PROFESSIONAL DEVELOPMENT (CPD)",
        "Cloud Architect Certificate — Cloud Academy (2024)",
        "- Self-study: Rust and Kubernetes exam prep (in progress)",
    ])
    experience_row: dict[str, object] = {
        "company": "Beta Systems",
        "title": "Backend Engineer",
        "start_date": "2021-01",
        "end_date": "2023-12",
        "skills": ["Docker", "Python"],
        "highlights": ["Shipped containerized services with Docker and Python."],
    }
    credential_row: dict[str, object] = {"name": "Cloud Architect Certificate", "date": "2024"}
    answer: dict[str, object] = {
        "complete": True,
        "first_name": "Alex",
        "last_name": f"Morgan{n}",
        "location_country": "Canada",
        "experience": [experience_row],
        "skills": [
            {"name": "Python", "source_category": "Languages"},
            {"name": "SQL", "source_category": "Languages"},
            {"name": "Rust", "source_category": "CPD"},
            {"name": "Kubernetes", "source_category": "CPD"},
        ],
        "credentials": [credential_row],
    }
    bloated_answer: dict[str, object] = {
        **answer,
        "middle_name": None,
        "professional_summary": None,
        "projects": [],
        "education": [],
        "languages": [],
        "interests": [],
        "links": [],
        "experience": [{**experience_row, "location": None, "employment_type": None}],
        "skills": [
            *answer["skills"],  # type: ignore[misc]
            {"name": "Docker", "source_category": None},
        ],
        "credentials": [{**credential_row, "issuer": None, "description": None, "skills": None}],
    }
    return Resume(
        key=key,
        text=text,
        answer=answer,
        section=("Python", "SQL"),
        bullets=("Docker",),
        split=split,
        forbidden_skills=("Rust", "Kubernetes"),
        expected_skills=("Python", "SQL", "Docker"),
        expected_categories=(("Python", "Languages"), ("SQL", "Languages")),
        expected_positions=(("Beta Systems", "Backend Engineer", "remote"),),
        expected_credentials=(("Cloud Architect Certificate", "Cloud Academy"),),
        expected_header_location=("Vancouver", "BC"),
        bloated_answer=bloated_answer,
    )


def _master_cv_parity_cases(first: int) -> tuple[Resume, ...]:
    return (
        _master_cv_full_parity(first, "tuning"),
        _master_cv_full_parity(first + 1, "held-out"),
        _master_cv_cpd_parity(first + 2, "tuning"),
        _master_cv_cpd_parity(first + 3, "held-out"),
    )


def build_corpus(seed: int = 16, postings: int = 160, resumes: int = 60) -> Corpus:
    return Corpus(
        (
            *(_posting(i, Random(seed * 10_000 + i)) for i in range(postings)),
            _long_headingless(postings),
            *_v7_cases(postings + 1),
            *_v8_cases(postings + 8),
        ),
        (
            *(_resume(i, Random(seed * 10_000 + 5_000 + i)) for i in range(resumes)),
            *_master_cv_parity_cases(resumes),
        ),
    )
