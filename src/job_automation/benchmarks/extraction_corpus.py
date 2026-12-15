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


def build_corpus(seed: int = 16, postings: int = 160, resumes: int = 60) -> Corpus:
    return Corpus(
        (
            *(_posting(i, Random(seed * 10_000 + i)) for i in range(postings)),
            _long_headingless(postings),
            *_v7_cases(postings + 1),
            *_v8_cases(postings + 8),
        ),
        tuple(_resume(i, Random(seed * 10_000 + 5_000 + i)) for i in range(resumes)),
    )
