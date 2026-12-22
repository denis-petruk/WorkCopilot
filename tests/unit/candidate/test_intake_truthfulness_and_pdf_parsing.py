"""S38-01..S38-03: intake truthfulness, PDF/PII parsing, and deterministic recovery."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import count

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.extraction import (
    _extract_status_caveats,
    clean_candidate_skills,
    map_extracted_resume_indexed,
    normalize_position_location,
    partition_planned_lines,
    project_tech_stacks,
    section_skills,
    validate_and_normalize_extraction,
)
from job_automation.candidate.domain.intake import (
    DecodedDocument,
    ExtractedResume,
    IntakeReviewState,
    PendingArtifact,
)
from job_automation.candidate.domain.models import Candidate, Location
from job_automation.candidate.domain.privacy import (
    extract_and_scrub_local_pii,
    sanitize_redacted_values,
)
from job_automation.candidate.domain.skill_names import PlainSkillNames, match_text
from job_automation.candidate.ports import (
    ArtifactStorePort,
    CandidateRepository,
    DocumentDecoderPort,
    ResumeExtractionPort,
)
from job_automation.skills.domain.models import CandidateSkill

_NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)


def _ids() -> Callable[[str], str]:
    counter = count(1)
    return lambda prefix: f"{prefix}-{next(counter)}"


class _FakeDecoder(DocumentDecoderPort):
    def __init__(self, text: str) -> None:
        self._text = text

    def decode(self, raw_bytes: bytes, *, filename: str, media_type: str | None = None) -> DecodedDocument:
        return DecodedDocument(self._text, "txt", "text/plain", "sha-" + str(len(raw_bytes)), filename)


class _NoopArtifacts(ArtifactStorePort):
    @contextmanager
    def import_lock(self) -> Iterator[bool]:
        yield True

    def write_reserved_artifact(self, artifact: PendingArtifact, raw_bytes: bytes) -> None:
        return None

    def delete_staged_or_orphan(self, artifact_id: str, rel_path: str) -> None:
        return None

    def cleanup_orphan_files(self, *, is_referenced: Callable[[str, str], bool], now: datetime) -> int:
        return 0


class _FakeExtractor(ResumeExtractionPort):
    def __init__(self, payload: ExtractedResume) -> None:
        self._payload = payload

    async def extract(self, text: str) -> ExtractedResume:
        return self._payload


class _MemoryRepo(CandidateRepository):
    def __init__(self, initial: Candidate | None = None, review: IntakeReviewState | None = None) -> None:
        self.candidate = initial
        self.review = review
        self.shas: dict[str, str] = {}

    def get_active_candidate(self) -> tuple[Candidate, IntakeReviewState | None] | None:
        return None if self.candidate is None else (self.candidate, self.review)

    def get_artifact_sha256(self, artifact_id: str) -> str | None:
        return self.shas.get(artifact_id)

    def reserve_pending_artifact(self, artifact: PendingArtifact) -> None:
        self.shas[artifact.artifact_id] = artifact.sha256

    def delete_pending_artifact(self, artifact_id: str) -> None:
        self.shas.pop(artifact_id, None)

    def upsert_upfront_candidate(
        self, candidate: Candidate, review: IntakeReviewState, *, expected_revision: int | None
    ) -> Candidate:
        self.candidate = candidate
        self.review = review
        return candidate

    def commit_intake_result(
        self,
        *,
        candidate: Candidate,
        review: IntakeReviewState,
        promote_artifact_id: str | None,
        expected_revision: int | None,
        now: datetime,
    ) -> Candidate:
        saved = candidate.model_copy(
            update={"revision": (expected_revision or 0) + 1, "intake_status": "in_review"}
        )
        self.candidate = saved
        self.review = review
        return saved

    def save_review_update(
        self, *, candidate: Candidate, review: IntakeReviewState, expected_revision: int
    ) -> Candidate:
        self.candidate = candidate
        self.review = review
        return candidate

    def reconcile_orphan_artifacts(self, store: ArtifactStorePort, *, now: datetime) -> int:
        return 0


def test_planned_and_study_skills_excluded_preserving_verified() -> None:  # S38-01
    source = (
        "Pat Doe\n"
        "TECHNICAL SKILLS\n"
        "Languages: Python, SQL\n\n"
        "EXPERIENCE\n"
        "Acme Corp — Developer (2023 – Present)\n"
        "- Built backend services with Python and SQL.\n\n"
        "Planned Portfolio Development (Not Yet Verified)\n"
        "- Build RAG service using vector and lexical retrieval in Python.\n"
        "Current study: GraphRAG\n"
    )
    payload = ExtractedResume.model_validate({
        "first_name": "Pat",
        "last_name": "Doe",
        "experience": [
            {
                "company": "Acme Corp",
                "title": "Developer",
                "start_date": "2023",
                "end_date": "Present",
                "skills": ["Python", "SQL", "RAG"],
            }
        ],
        "projects": [
            {
                "name": "Planned Portfolio Development (Not Yet Verified)",
                "skills": ["RAG", "vector and lexical retrieval", "Python"],
            }
        ],
        "skills": [
            {"name": "Python", "source_category": "Languages"},
            {"name": "SQL", "source_category": "Languages"},
            {"name": "RAG", "source_category": "Planned"},
            {"name": "vector and lexical retrieval", "source_category": "Planned"},
            {"name": "GraphRAG", "source_category": "Current study"},
        ],
    })
    normalized = validate_and_normalize_extraction(payload, source_text=source)
    candidate, _, _ = map_extracted_resume_indexed(normalized.payload, id_factory=_ids())
    names = {sk.name for sk in candidate.skills}
    assert {"Python", "SQL"} <= names
    assert "RAG" not in names
    assert "vector and lexical retrieval" not in names
    assert "GraphRAG" not in names

    # Re-load over a dirty DB containing previously leaked planned skills purges them.
    dirty_candidate = candidate.model_copy(
        update={
            "revision": 1,
            "skills": [
                *candidate.skills,
                CandidateSkill(candidate_skill_id="csk-leaked-rag", name="RAG"),
                CandidateSkill(candidate_skill_id="csk-leaked-graphrag", name="GraphRAG"),
            ],
        }
    )
    repo = _MemoryRepo(initial=dirty_candidate, review=IntakeReviewState(base_revision=1))
    service = CandidateIntakeService(
        decoder=_FakeDecoder(source),
        artifact_store=_NoopArtifacts(),
        extractor=_FakeExtractor(payload),
        repository=repo,
        clock=lambda: _NOW,
    )
    saved, _ = asyncio.run(
        service.ingest_and_extract_resume(private_lines=(), 
            raw_bytes=source.encode(), filename="cv.txt", expected_revision=1, owner_name="Pat Doe"
        )
    )
    saved_names = {sk.name for sk in saved.skills}
    assert {"Python", "SQL"} <= saved_names
    assert "RAG" not in saved_names
    assert "GraphRAG" not in saved_names
    assert "vector and lexical retrieval" not in saved_names

    # F2: unverified phrasings must route to unverified_lines, never verified_lines.
    variant_source = (
        "Pat Doe\n"
        "PROJECTS\n"
        "QueryBridge\n"
        "- Local SQL assistant\n"
        "No completed hands-on implementation of Kafka.\n"
        "No hands-on implementation of Terraform.\n"
        "Planned: Rust\n"
        "Status: Planned Kubernetes\n"
    )
    verified_lines, unverified_lines = partition_planned_lines(variant_source)
    assert "No completed hands-on implementation of Kafka." in unverified_lines
    assert "No hands-on implementation of Terraform." in unverified_lines
    assert "Planned: Rust" in unverified_lines
    assert "Status: Planned Kubernetes" in unverified_lines
    assert not any("Kafka" in line or "Terraform" in line or "Rust" in line or "Kubernetes" in line
                   for line in verified_lines)


def test_prototype_status_caveat_keeps_completed_project_skills() -> None:  # S38-01
    source = (
        "Pat Doe\n"
        "EXPERIENCE\n"
        "Acme Corp — Engineer (2023 – Present)\n"
        "- Built APIs with Python and FastAPI.\n\n"
        "PROJECTS\n"
        "QueryBridge\n"
        "2025 · github.com/pat/qb\n"
        "- Local SQL assistant\n"
        "Technologies: Python, FastAPI, SQLite\n"
        "Status: Early-stage prototype\n"
    )
    payload = ExtractedResume.model_validate({
        "first_name": "Pat",
        "last_name": "Doe",
        "experience": [
            {
                "company": "Acme Corp",
                "title": "Engineer",
                "start_date": "2023",
                "end_date": "Present",
                "skills": ["Python", "FastAPI"],
            }
        ],
        "projects": [
            {
                "name": "QueryBridge",
                "highlights": ["Local SQL assistant", "Status: Early-stage prototype"],
                "skills": ["Python", "FastAPI", "SQLite"],
            }
        ],
        "skills": [],
    })
    normalized = validate_and_normalize_extraction(payload, source_text=source)
    candidate, _, _ = map_extracted_resume_indexed(
        normalized.payload, id_factory=_ids(), tech_stacks=project_tech_stacks(source)
    )
    cleaned = clean_candidate_skills(candidate.skills, names=PlainSkillNames(), source_text=source)
    assert {"Python", "FastAPI", "SQLite"} <= {sk.name for sk in cleaned}


def test_pdf_glyph_cleanup_categories_and_wrapped_slash_phrases() -> None:  # S38-02
    text = (
        "TECHNICAL SKILLS\n"
        "\x7f Backend & APIs: ASP.NET Core, Entity Framework\n"
        "Core, RESTful APIs\n"
        "\x7f Architecture: Unit/Integration Testing, CI/CD, Git/GitHub\n"
    )
    skills = dict(section_skills(text))
    assert skills == {
        "ASP.NET Core": "Backend & APIs",
        "Entity Framework Core": "Backend & APIs",
        "RESTful APIs": "Backend & APIs",
        "Unit/Integration Testing": "Architecture",
        "CI/CD": "Architecture",
        "Git": "Architecture",
        "GitHub": "Architecture",
    }
    assert match_text("\x7f\ue001Entity Framework Core\x00") == "entity framework core"


def test_header_middle_dot_contact_extracts_city_region_only() -> None:  # S38-02
    text = (
        "Pat Doe\n"
        "Toronto, ON, Canada · +1 416-555-0100 · pat@example.test\n\n"
        "EXPERIENCE\n"
        "Acme Corp · Toronto, ON, Canada\n"
    )
    local = extract_and_scrub_local_pii(text)
    assert (local.city, local.region, local.country) == ("Toronto", "ON", "Canada")
    assert local.phone_number == "+1 416-555-0100"
    assert local.email == "pat@example.test"
    header_part, body_part = local.llm_safe_text.split("EXPERIENCE", 1)
    assert "Toronto" not in header_part
    assert "416-555-0100" not in header_part
    assert "pat@example.test" not in header_part
    assert "·" not in header_part
    assert "Acme Corp · Toronto, ON, Canada" in body_part
    # Single-field payload strings must not have body locations wiped by header rule.
    assert sanitize_redacted_values({"location": "Toronto, ON, Canada"}) == {"location": "Toronto, ON, Canada"}


def test_extract_and_scrub_local_pii_signature_and_separated_value_sanitization() -> None:  # F1
    assert list(inspect.signature(extract_and_scrub_local_pii).parameters) == ["decoded_text"]
    assert sanitize_redacted_values({"location": "Acme Corp · Toronto, ON, Canada"}) == {
        "location": "Acme Corp · Toronto, ON, Canada"
    }
    assert sanitize_redacted_values({"location": "Toronto, ON, Canada | Hybrid"}) == {
        "location": "Toronto, ON, Canada | Hybrid"
    }


def test_project_tech_stack_fields_status_caveat_and_leadership() -> None:  # S38-03
    source = (
        "Pat Doe\n"
        "pat@example.test\n\n"
        "EXPERIENCE\n"
        "Senior Developer, Acme Corp\n"
        "Toronto, ON, Canada · 2022 – Present\n"
        "- Delivered core services\n\n"
        "PROJECTS\n"
        "QueryBridge — Local SQL Assistant\n"
        "2025 · github.com/pat/qb\n"
        "- Built deterministic SQL planner\n"
        "Technologies: Python, FastAPI, SQLite\n"
        "Status: Prototype\n\n"
        "EDUCATION\n"
        "State University\n"
        "B.Sc. in Computer Science (2018 – 2022)\n\n"
        "CERTIFICATIONS\n"
        "Azure Fundamentals — Microsoft\n\n"
        "TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT\n"
        "Open Source Maintainer — LocalTools (2023 – Present)\n"
        "- Reviewed community pull requests\n\n"
        "CPD\n"
        "Current study: GraphRAG\n"
    )
    payload = ExtractedResume.model_validate({
        "first_name": "Pat",
        "last_name": "Doe",
        "experience": [
            {
                "company": "Acme Corp",
                "title": "Senior Developer",
                "location": None,
                "start_date": "2022",
                "end_date": "Present",
                "highlights": ["Delivered core services"],
                "skills": ["Python"],
            }
        ],
        "projects": [
            {
                "name": "QueryBridge — Local SQL Assistant",
                "highlights": ["Built deterministic SQL planner"],
                "links": [{"type": "github", "url": "https://github.com/pat/qb"}],
                "skills": ["Python", "FastAPI", "SQLite"],
            }
        ],
        "education": [
            {
                "institution": "State University",
                "program": "B.Sc. in Computer Science",
                "credential": None,
                "start_date": "2018",
                "end_date": "2022",
            }
        ],
        "credentials": [
            {
                "name": "Azure Fundamentals — Microsoft",
                "issuer": None,
            },
            {
                "name": "CPD Study Track",
                "skills": ["GraphRAG"],
            },
        ],
        "skills": [
            {"name": "Python"},
            {"name": "GraphRAG"},
        ],
    })
    normalized = validate_and_normalize_extraction(payload, source_text=source)
    candidate, _, _ = map_extracted_resume_indexed(
        normalized.payload,
        extract_and_scrub_local_pii(source),
        id_factory=_ids(),
        tech_stacks=project_tech_stacks(source),
    )
    assert candidate.projects[0].tech_stack == "Python, FastAPI, SQLite"
    assert "Status: Prototype" in candidate.projects[0].highlights
    assert candidate.education[0].credential == "B.Sc."
    assert candidate.education[0].program == "Computer Science"
    assert candidate.employment[0].positions[0].location == Location(city="Toronto", region="ON", country="Canada")
    assert candidate.credentials[0].issuer == "Microsoft"
    # Leadership/community entries are projects, never positions (owner decision, resume-extraction-v14).
    assert any(
        project.name == "Open Source Maintainer"
        and project.description == "LocalTools · 2023 – Present"
        and project.highlights == ["Reviewed community pull requests"]
        for project in candidate.projects
    )
    assert not any(pos.title == "Open Source Maintainer" for emp in candidate.employment for pos in emp.positions)
    assert "GraphRAG" not in {sk.name for sk in candidate.skills}

    # Hybrid and 3-part location normalization
    assert normalize_position_location("Toronto, Ontario, Canada") == (
        Location(city="Toronto", region="Ontario", country="Canada"),
        False,
    )
    assert normalize_position_location("Toronto, ON, Canada (Hybrid)") == (
        Location(city="Toronto", region="ON", country="Canada"),
        False,
    )


def test_leadership_recovery_stops_at_planned_sections() -> None:  # F1
    source = (
        "Pat Doe\n"
        "pat@example.test\n\n"
        "TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT\n"
        "Open Source Maintainer — LocalTools (2023 – Present)\n"
        "- Reviewed community pull requests\n\n"
        "Planned Portfolio Development (Not Yet Verified)\n"
        "- Build RAG service using vector and lexical retrieval.\n"
        "Current study: GraphRAG\n"
    )
    payload = ExtractedResume.model_validate({"first_name": "Pat", "last_name": "Doe", "experience": [], "skills": []})
    normalized = validate_and_normalize_extraction(payload, source_text=source)
    candidate, _, _ = map_extracted_resume_indexed(normalized.payload, id_factory=_ids())
    assert not candidate.employment  # leadership entries are projects, never positions
    project_text = [
        f"{project.name} {project.description} {' '.join(project.highlights)}" for project in candidate.projects
    ]
    assert any("Open Source Maintainer" in text and "LocalTools" in text for text in project_text)
    for text in project_text:
        assert "Planned" not in text
        assert "GraphRAG" not in text
        assert "Current study" not in text
        assert "Community Involvement Planned" not in text
    assert not any("Planned Portfolio" in text or "Current study" in text for text in project_text)


def test_long_form_degree_credentials_split_without_greedy_program() -> None:  # F3
    for program, credential, expected_program in (
        ("Bachelor of Science in Computer Science", "Bachelor of Science", "Computer Science"),
        ("Master of Science in Data Science", "Master of Science", "Data Science"),
        ("Bachelor of Science", "Bachelor of Science", None),
    ):
        payload = ExtractedResume.model_validate({
            "first_name": "Pat",
            "last_name": "Doe",
            "education": [{"institution": "State University", "program": program, "credential": None}],
            "skills": [],
        })
        normalized = validate_and_normalize_extraction(payload, source_text=f"EDUCATION\nState University\n{program}\n")
        candidate, _, _ = map_extracted_resume_indexed(normalized.payload, id_factory=_ids())
        assert candidate.education[0].credential == credential
        assert candidate.education[0].program == expected_program


def test_plain_stack_line_under_project_name_does_not_become_caveat_key() -> None:  # F4-R1
    source = "PROJECTS\nQueryBridge\nPython, FastAPI, SQLite\nStatus: Prototype\n"
    assert _extract_status_caveats(source) == {match_text("QueryBridge"): "Status: Prototype"}
    assert project_tech_stacks(source) == {match_text("QueryBridge"): "Python, FastAPI, SQLite"}
