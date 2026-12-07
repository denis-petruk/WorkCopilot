"""Synthetic extraction normalization and v2 mapping guarantees."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from io import BytesIO
from itertools import count

import pytest
from docx import Document
from PIL import Image
from pydantic import ValidationError
from pypdf import PdfWriter
from reportlab.lib.utils import ImageReader  # type: ignore[import-untyped]
from reportlab.pdfgen.canvas import Canvas  # type: ignore[import-untyped]

from job_automation.candidate.extraction import (
    ExtractionNotice,
    bind_extraction_notices,
    map_extracted_resume,
    map_extracted_resume_indexed,
    validate_and_normalize_extraction,
)
from job_automation.candidate.intake_contracts import (
    ExtractedCredential,
    ExtractedEducation,
    ExtractedExperience,
    ExtractedLink,
    ExtractedPositionLink,
    ExtractedProject,
    ExtractedResume,
    ExtractedSkill,
)
from job_automation.candidate.privacy import LocalPIIExtraction
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.shared.errors import (
    ArtifactSizeLimitError,
    EncryptedDocumentError,
    ScannedDocumentNeedsOCRError,
    UnsupportedMediaTypeError,
)

SOURCE = "Maya Lin\nExperience\nDeveloper, Harbor Tools, 2024-02 to 2024-05\nSkills\nPython\n"


def _ids() -> Callable[[str], str]:
    counter = count(1)

    def make(prefix: str) -> str:
        return f"{prefix}-{next(counter)}"

    return make


def _experience(payload: ExtractedResume, index: int = 0) -> ExtractedExperience:
    assert payload.experience is not None
    return payload.experience[index]


def _project(payload: ExtractedResume, index: int = 0) -> ExtractedProject:
    assert payload.projects is not None
    return payload.projects[index]


def _education(payload: ExtractedResume, index: int = 0) -> ExtractedEducation:
    assert payload.education is not None
    return payload.education[index]


def _prose_payload() -> ExtractedResume:
    return ExtractedResume(
        experience=[
            ExtractedExperience(
                company="Harbor Tools",
                title="Developer",
                employment_type="Built checks and measured review time.",
                start_date="2024-02",
                end_date="2024-05",
                highlights=["Original bullet."],
            )
        ]
    )


def test_prose_employment_type_moves_to_highlights_with_a_blocking_notice() -> None:
    normalized = validate_and_normalize_extraction(_prose_payload(), source_text=SOURCE)
    role = _experience(normalized.payload)
    assert role.employment_type is None
    assert role.highlights == ["Original bullet.", "Built checks and measured review time."]
    assert normalized.notices == (
        ExtractionNotice(
            "position",
            0,
            "employment_type",
            "misplaced_prose_recovered",
            True,
            "Built checks and measured review time.",
        ),
    )


def test_short_employment_type_is_kept() -> None:
    payload = _prose_payload()
    role = _experience(payload)
    role.employment_type = "Co-op"
    normalized = validate_and_normalize_extraction(payload, source_text=SOURCE)
    assert _experience(normalized.payload).employment_type == "Co-op"
    assert normalized.notices == ()


def test_link_must_be_present_in_source_text() -> None:
    payload = ExtractedResume(
        projects=[
            ExtractedProject(
                name="Intake Verifier",
                description="Deployed on Render.",
                links=[
                    ExtractedLink(type="Repository", url="https://forge.example.invalid/demo-project"),
                    ExtractedLink(type="Host", url="https://render.com/"),
                ],
            )
        ],
        links=[ExtractedLink(type="Portfolio", url="ftp://maya.example.invalid/cv")],
    )
    source = "Maya Lin\nProject: Intake Verifier\nhttps://forge.example.invalid/demo-project\n"
    normalized = validate_and_normalize_extraction(payload, source_text=source)
    links = _project(normalized.payload).links
    assert links is not None
    assert [link.url for link in links] == ["https://forge.example.invalid/demo-project"]
    assert normalized.payload.links == []
    assert {(notice.entity_kind, notice.reason) for notice in normalized.notices} == {
        ("project", "unsupported_url_dropped"),
        ("resume", "unsupported_url_dropped"),
    }
    assert all(not notice.blocking for notice in normalized.notices)


def test_wire_dates_are_normalized_and_present_is_canonicalized() -> None:
    payload = ExtractedResume(
        experience=[
            ExtractedExperience(company="A", title="Dev", start_date="Sep 2023", end_date="Present"),
        ],
        projects=[ExtractedProject(name="B", start_date="2024", end_date="2025-01")],
    )
    normalized = validate_and_normalize_extraction(payload, source_text="A\nB\n")
    role = _experience(normalized.payload)
    assert (role.start_date, role.end_date) == ("2023-09", "Present")
    project = _project(normalized.payload)
    assert (project.start_date, project.end_date) == ("2024", "2025-01")


def test_reversed_dates_are_cleared_with_a_blocking_notice() -> None:
    payload = ExtractedResume(
        experience=[ExtractedExperience(company="A", title="Dev", start_date="2025-01", end_date="2024-01")]
    )
    normalized = validate_and_normalize_extraction(payload, source_text="A\n")
    role = _experience(normalized.payload)
    assert (role.start_date, role.end_date) == (None, None)
    assert normalized.notices[0].reason == "date_consistency_requires_review"
    assert normalized.notices[0].blocking is True


def test_education_expected_end_date_and_status() -> None:
    payload = ExtractedResume(
        education=[
            ExtractedEducation(
                institution="Harbor College",
                program="Computing Systems",
                end_date="Expected Sep 2027",
            )
        ]
    )
    normalized = validate_and_normalize_extraction(payload, source_text="Harbor College\n")
    entry = _education(normalized.payload)
    assert (entry.end_date, entry.end_date_status) == ("2027-09", "expected")


def test_is_current_is_derived_from_wire_end_date() -> None:
    payload = ExtractedResume(
        experience=[
            ExtractedExperience(company="A", title="Current", start_date="2025-06", end_date="Present"),
            ExtractedExperience(company="B", title="Past", start_date="2024-02", end_date="2024-05"),
            ExtractedExperience(company="C", title="Silent"),
        ]
    )
    candidate = map_extracted_resume(payload, id_factory=_ids())
    current = candidate.employment[0].positions[0]
    past = candidate.employment[1].positions[0]
    silent = candidate.employment[2].positions[0]
    assert (current.is_current, current.end_date) == (True, None)
    assert (past.is_current, past.end_date) == (False, "2024-05")
    assert (silent.is_current, silent.end_date) == (None, None)


def test_mapping_derives_highlights_and_education_details() -> None:
    payload = ExtractedResume(
        experience=[
            ExtractedExperience(
                company="Harbor Tools",
                title="Developer",
                location="Toronto, ON",
                employment_type="Co-op",
                start_date="2024-02",
                end_date="2024-05",
                highlights=["Cut review time from 4 hours to 2."],
            )
        ],
        education=[
            ExtractedEducation(
                institution="Harbor College",
                program="Computing Systems",
                credential=None,
                location="Toronto, ON",
                start_date="2023-09",
                end_date="2027-09",
                end_date_status="expected",
                coursework=["Database Systems"],
            )
        ],
        interests=["Developer tooling"],
    )
    candidate = map_extracted_resume(payload, id_factory=_ids())
    position = candidate.employment[0].positions[0]
    assert position.highlights == ["Cut review time from 4 hours to 2."]
    assert (position.employment_type, position.location) == ("Co-op", "Toronto, ON")
    education = candidate.education[0]
    assert (education.institution, education.program, education.credential) == (
        "Harbor College",
        "Computing Systems",
        None,
    )
    assert (education.end_date, education.end_date_status) == ("2027-09", "expected")
    assert education.coursework == ["Database Systems"]
    assert candidate.interests == ["Developer tooling"]


def test_section_skills_resolve_to_four_way_evidence() -> None:
    payload = ExtractedResume(
        experience=[
            ExtractedExperience(
                company="Harbor Tools",
                title="Developer",
                start_date="2024-02",
                end_date="2024-05",
                skills=["Python"],
            )
        ],
        projects=[
            ExtractedProject(name="Intake Verifier", start_date="2024-04", end_date="2024-06", skills=["Python"]),
        ],
        education=[ExtractedEducation(institution="Harbor College", skills=["SQL"])],
        credentials=[ExtractedCredential(name="Data Workshop", skills=["SQL"])],
        skills=[ExtractedSkill(name="Python", source_category="Languages")],
    )
    candidate = map_extracted_resume(payload, id_factory=_ids())
    skills = {skill.name: skill for skill in candidate.skills}
    assert set(skills) == {"Python", "SQL"}
    python = skills["Python"]
    assert python.source_category == "Languages"
    assert python.position_ids == [candidate.employment[0].positions[0].position_id]
    assert python.project_ids == [candidate.projects[0].project_id]
    sql = skills["SQL"]
    assert sql.source_category is None
    assert sql.education_ids == [candidate.education[0].education_id]
    assert sql.credential_ids == [candidate.credentials[0].credential_id]


def test_project_links_to_its_position_only_when_unambiguous() -> None:
    payload = ExtractedResume(
        experience=[
            ExtractedExperience(
                company="Harbor Tools", title="Developer", start_date="2024-02", end_date="2024-05",
            )
        ],
        projects=[
            ExtractedProject(
                name="Query Bench",
                start_date="2024-04",
                position=ExtractedPositionLink(company="Harbor Tools", title="Developer", start_date="2024-02"),
            )
        ],
    )
    candidate = map_extracted_resume(payload, id_factory=_ids())
    position_id = candidate.employment[0].positions[0].position_id
    assert candidate.projects[0].position_id == position_id


def test_mapping_recovers_prose_employment_type_standalone() -> None:
    candidate = map_extracted_resume(_prose_payload(), id_factory=_ids())
    position = candidate.employment[0].positions[0]
    assert position.employment_type is None
    assert position.highlights[-1] == "Built checks and measured review time."


def test_mapping_uses_local_contact_facts_and_keeps_http_links() -> None:
    local = LocalPIIExtraction(
        email="maya.lin@example.invalid",
        phone_number="+1 416 555 0199",
        street="42 Harbor Street",
        unit="3B",
        city="Toronto",
        region="ON",
        postal_code="M5V 1A1",
        country="Canada",
    )
    payload = ExtractedResume(
        links=[
            ExtractedLink(type="Portfolio", url="https://maya.example.invalid/work"),
            ExtractedLink(type="Broken", url="ftp://maya.example.invalid/cv"),
        ],
    )
    candidate = map_extracted_resume(payload, local, id_factory=_ids())
    facts = candidate.personal_info
    assert facts.email == "maya.lin@example.invalid"
    assert facts.location is not None
    assert (facts.location.street, facts.location.unit, facts.location.region) == (
        "42 Harbor Street",
        "3B",
        "ON",
    )
    assert [link.url for link in candidate.links] == ["https://maya.example.invalid/work"]


def test_notices_bind_to_allocated_entity_ids() -> None:
    normalized = validate_and_normalize_extraction(_prose_payload(), source_text=SOURCE)
    candidate = map_extracted_resume(normalized.payload, id_factory=_ids())
    gaps = bind_extraction_notices(candidate, normalized.notices)
    position_id = candidate.employment[0].positions[0].position_id
    assert len(gaps) == 1
    assert gaps[0].field_key == f"position:{position_id}.employment_type"
    assert gaps[0].reason == "misplaced_prose_recovered"
    assert gaps[0].blocking is True
    assert gaps[0].detail == "Built checks and measured review time."


def test_notice_for_out_of_range_index_is_skipped() -> None:
    candidate = map_extracted_resume(ExtractedResume(), id_factory=_ids())
    notice = ExtractionNotice("position", 3, "employment_type", "misplaced_prose_recovered", True, None)
    assert bind_extraction_notices(candidate, [notice]) == ()


def test_section_skills_reject_blank_names() -> None:
    with pytest.raises(ValidationError):
        ExtractedExperience(company="A", title="Dev", skills=["  ", "Python"])


def test_mapping_rejects_invalid_extracted_field() -> None:
    with pytest.raises(ValidationError):
        ExtractedExperience(company="", title="Dev")


def test_interleaved_company_roles_bind_notice_to_exact_experience_position() -> None:
    payload = ExtractedResume(
        experience=[
            ExtractedExperience(company="Harbor Tools", title="Junior Dev", start_date="2022-01", end_date="2022-08"),
            ExtractedExperience(
                company="Northbeam",
                title="Engineer",
                employment_type="Built checks and measured review time.",
                start_date="2023-01",
                end_date="2023-12",
            ),
            ExtractedExperience(company="Harbor Tools", title="Senior Dev", start_date="2024-01", end_date="2024-05"),
        ]
    )
    normalized = validate_and_normalize_extraction(payload, source_text="Harbor Tools\nNorthbeam\n")
    candidate, position_ids = map_extracted_resume_indexed(normalized.payload, id_factory=_ids())
    gaps = bind_extraction_notices(candidate, normalized.notices, position_ids=position_ids)
    northbeam_pos = next(emp for emp in candidate.employment if emp.company == "Northbeam").positions[0]
    assert len(gaps) == 1
    assert gaps[0].field_key == f"position:{northbeam_pos.position_id}.employment_type"
    assert gaps[0].blocking is True


def test_invalid_calendar_date_emits_blocking_notice_and_maps_safely() -> None:
    payload = ExtractedResume(
        experience=[
            ExtractedExperience(company="Harbor Tools", title="Dev", start_date="2024-01", end_date="2024-02-31"),
        ],
        education=[ExtractedEducation(institution="Harbor College", start_date="2023-09", end_date="2024-02-31")],
    )
    normalized = validate_and_normalize_extraction(payload, source_text="Harbor Tools\nHarbor College\n")
    assert _experience(normalized.payload).start_date is None
    assert _experience(normalized.payload).end_date is None
    assert _education(normalized.payload).start_date is None
    assert _education(normalized.payload).end_date is None
    assert len(normalized.notices) == 2
    assert all(notice.reason == "date_consistency_requires_review" and notice.blocking for notice in normalized.notices)

    direct = map_extracted_resume(payload, id_factory=_ids())
    assert direct.employment[0].positions[0].is_current is None
    assert direct.education[0].end_date is None


@pytest.mark.parametrize(
    ("extra", "expected_names", "expected_present"),
    [
        pytest.param({}, [], False, id="omitted"),
        pytest.param({"languages": None}, [], False, id="explicit-unknown"),
        pytest.param({"languages": []}, [], True, id="explicit-empty"),
        pytest.param({"languages": [{"name": "English"}]}, ["English"], True, id="provided"),
    ],
)
def test_mapping_preserves_supplied_languages(
    extra: dict[str, object], expected_names: list[str], expected_present: bool,
) -> None:
    payload = ExtractedResume.model_validate({"first_name": "Test", "last_name": "Example", **extra})
    candidate = map_extracted_resume(payload, id_factory=_ids())

    assert ("languages" in payload.model_fields_set) == ("languages" in extra)
    assert ("languages" in candidate.model_dump(exclude_unset=True)) == expected_present
    assert [language.name for language in candidate.languages] == expected_names


def test_mapping_leaves_missing_family_name_unset_for_review() -> None:
    candidate = map_extracted_resume(ExtractedResume(first_name="Test"), id_factory=_ids())

    assert candidate.personal_info.first_name == "Test"
    assert candidate.personal_info.last_name is None
    assert "last_name" not in candidate.personal_info.model_dump(exclude_unset=True)


def test_mapping_preserves_nested_fields_and_links_entities() -> None:
    payload = ExtractedResume.model_validate({
        "experience": [
            {"company": "Synthetic Studio", "title": "Engineer", "start_date": "2022"},
            {
                "company": "Synthetic Studio",
                "title": "Lead Engineer",
                "start_date": "2024-01",
                "highlights": [],
                "employment_type": None,
                "skills": ["Python"],
            },
        ],
        "projects": [{
            "name": "Synthetic Query Index",
            "position": {"company": "Synthetic Studio", "title": "Lead Engineer", "start_date": "2024-01"},
            "skills": ["python"],
        }],
    })

    candidate = map_extracted_resume(payload, id_factory=_ids())
    [employment] = candidate.employment
    first, second = employment.positions
    [project] = candidate.projects
    [skill] = candidate.skills
    assert first.start_date == "2022"
    assert second.start_date == "2024-01"
    assert second.highlights == []
    assert payload.experience and "employment_type" in payload.experience[1].model_fields_set
    assert second.employment_type is None
    assert project.position_id == second.position_id
    assert skill.position_ids == [second.position_id]
    assert skill.project_ids == [project.project_id]


def test_decoder_checks_bytes_media_markdown_and_docx_and_returns_digest() -> None:
    data = "Synthetic résumé text\n".encode()
    decoder = LocalDocumentDecoder(max_bytes=1_000_000, max_pages=1)
    result = decoder.decode(data, filename="upload/synthetic.txt", media_type="text/plain")
    assert result.text == data.decode()
    assert result.sha256 == sha256(data).hexdigest()
    assert result.original_filename == "synthetic.txt"

    md_result = decoder.decode(b"# Synthetic\nPython\n", filename="resume.md", media_type="text/plain")
    assert md_result.ext == "md" and "Python" in md_result.text

    docx_buffer = BytesIO()
    doc = Document()
    doc.add_paragraph("Maya Lin")
    table = doc.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Python"
    doc.save(docx_buffer)
    docx_result = decoder.decode(docx_buffer.getvalue(), filename="synthetic.docx")
    assert docx_result.ext == "docx" and "Maya Lin" in docx_result.text and "Python" in docx_result.text

    tight_decoder = LocalDocumentDecoder(max_bytes=len(data), max_pages=1)
    with pytest.raises(ArtifactSizeLimitError, match="byte_limit"):
        tight_decoder.decode(data + b"x", filename="synthetic.txt")
    with pytest.raises(UnsupportedMediaTypeError):
        tight_decoder.decode(data, filename="synthetic.txt", media_type="application/pdf")


@pytest.mark.parametrize(
    ("page_count", "encrypted", "error", "message"),
    [
        pytest.param(2, False, ArtifactSizeLimitError, "page_limit", id="max-pages"),
        pytest.param(1, True, EncryptedDocumentError, "encrypted_pdf", id="encrypted"),
        pytest.param(1, False, ScannedDocumentNeedsOCRError, "scanned_pdf", id="no-extractable-text"),
    ],
)
def test_decoder_rejects_pdf_before_extraction(
    page_count: int, encrypted: bool, error: type[Exception], message: str,
) -> None:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=250, height=250)
    if encrypted:
        writer.encrypt("fixture-password")
    buffer = BytesIO()
    writer.write(buffer)

    decoder = LocalDocumentDecoder(max_bytes=100_000, max_pages=1)
    with pytest.raises(error, match=message):
        decoder.decode(buffer.getvalue(), filename="synthetic.pdf")


@pytest.mark.parametrize("include_image", [False, True], ids=["blank-page", "image-only-page"])
def test_decoder_rejects_image_only_page_in_otherwise_text_pdf(include_image: bool) -> None:
    buffer = BytesIO()
    pdf = Canvas(buffer, pagesize=(250, 250))
    pdf.drawString(30, 100, "Synthetic Resume Text")
    pdf.showPage()
    if include_image:
        pdf.drawImage(ImageReader(Image.new("RGB", (5, 5), "black")), 30, 100)
    pdf.showPage()
    pdf.save()

    decoder = LocalDocumentDecoder(max_bytes=100_000, max_pages=2)
    if include_image:
        with pytest.raises(ScannedDocumentNeedsOCRError, match="scanned_pdf_page"):
            decoder.decode(buffer.getvalue(), filename="mixed.pdf")
    else:
        result = decoder.decode(buffer.getvalue(), filename="mixed.pdf")
        assert "Synthetic Resume Text" in result.text


def test_schemeless_links_are_normalized_only_when_supported_by_source() -> None:
    urls = ["linkedin.com/in/example-name-123", "github.com/example", "example-portfolio.vercel.app"]
    payload = ExtractedResume(
        links=[ExtractedLink(type="Profile", url=url) for url in [*urls, "invented.example.org/profile"]],
        projects=[ExtractedProject(name="Demo", links=[ExtractedLink(type="Repo", url=urls[1])])],
    )
    source = "Maya Example\n" + "\n".join(urls)
    normalized = validate_and_normalize_extraction(payload, source_text=source)
    assert normalized.payload.links is not None
    assert [link.url for link in normalized.payload.links] == ["https://" + url for url in urls]
    assert normalized.payload.projects is not None and normalized.payload.projects[0].links is not None
    assert normalized.payload.projects[0].links[0].url == "https://github.com/example"
    assert [notice.reason for notice in normalized.notices] == ["unsupported_url_dropped"]


def test_schemeless_link_boundaries_queries_and_punctuation() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Portfolio", url="example.org?view=portfolio"),
        ExtractedLink(type="Profile", url="github.com/example."),
        ExtractedLink(type="Invented", url="example.org?view=other"),
        ExtractedLink(type="Sensitive", url="example.org?ref=123456789"),
        ExtractedLink(type="Invented query", url="https://example.org?view=other"),
        ExtractedLink(type="Numeric query", url="example.net?view=12345678"),
    ])
    source = "example.org?view=portfolio. github.com/example. example.org?ref=123456789 example.net?view=12345678"
    normalized = validate_and_normalize_extraction(payload, source_text=source)
    assert normalized.payload.links is not None
    assert [link.url for link in normalized.payload.links] == [
        "https://example.org?view=portfolio", "https://github.com/example", "https://example.net?view=12345678",
    ]
    assert [notice.reason for notice in normalized.notices] == [
        "unsupported_url_dropped", "unsupported_url_dropped", "unsupported_url_dropped",
    ]


def test_url_evidence_preserves_ports_params_path_case_and_punctuation() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Exact", url="https://example.org:8443/Work;v=1."),
        ExtractedLink(type="Port", url="https://example.org/Work;v=1"),
        ExtractedLink(type="Params", url="https://example.org:8443/Work"),
        ExtractedLink(type="Case", url="https://example.org:8443/work;v=1"),
    ])
    result = validate_and_normalize_extraction(payload, source_text="https://example.org:8443/Work;v=1.")
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == ["https://example.org:8443/Work;v=1"]
    assert len(result.notices) == 3


def test_malformed_source_and_model_urls_do_not_abort_valid_links() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Invalid", url="https://["),
        ExtractedLink(type="Valid", url="https://example.org/Valid"),
    ])
    result = validate_and_normalize_extraction(payload, source_text="https://[ https://example.org/Valid")
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == ["https://example.org/Valid"]
    assert [notice.reason for notice in result.notices] == ["unsupported_url_dropped"]


def test_url_evidence_distinguishes_scheme_and_path_slashes() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Exact", url="http://example.org/Work//"),
        ExtractedLink(type="Scheme", url="https://example.org/Work//"),
        ExtractedLink(type="Slashes", url="http://example.org/Work"),
        ExtractedLink(type="Default", url="https://example.net/Profile"),
    ])
    result = validate_and_normalize_extraction(payload, source_text="http://example.org/Work// example.net/Profile")
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == ["http://example.org/Work//", "https://example.net/Profile"]
    assert len(result.notices) == 2


def test_invalid_url_authorities_do_not_support_prefix_or_interrupt_valid_link() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Prefix", url="https://example.org:8443"),
        ExtractedLink(type="Invalid port", url="https://example.net:99999/path"),
        ExtractedLink(type="Invalid text", url="https://example.com:bad/path"),
        ExtractedLink(type="Valid", url="https://valid.example/ok"),
    ])
    result = validate_and_normalize_extraction(
        payload, source_text="example.org:8443oops https://example.net:99999/path "
        "https://example.com:bad/path https://valid.example/ok"
    )
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == ["https://valid.example/ok"]
    assert len(result.notices) == 3


def test_balanced_url_parentheses_and_sentence_punctuation_preserve_identity() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Exact", url="https://example.org/Work_(Demo)"),
        ExtractedLink(type="Truncated", url="https://example.org/Work_(Demo"),
        ExtractedLink(type="Sentence", url="https://example.net/Work)."),
    ])
    result = validate_and_normalize_extraction(
        payload, source_text="https://example.org/Work_(Demo) https://example.net/Work)."
    )
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == [
        "https://example.org/Work_(Demo)", "https://example.net/Work"
    ]


def test_invalid_domain_suffixes_do_not_support_truncated_links() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Prefix", url="https://example.org"),
        ExtractedLink(type="Dots", url="https://example.net../path"),
        ExtractedLink(type="Valid", url="https://valid.example/ok"),
    ])
    result = validate_and_normalize_extraction(
        payload, source_text="example.org9/path example.net../path valid.example/ok"
    )
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == ["https://valid.example/ok"]


def test_schemeless_underscore_authority_does_not_support_prefix() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Prefix", url="https://example.org"),
        ExtractedLink(type="Valid", url="https://valid.example/ok"),
    ])
    result = validate_and_normalize_extraction(
        payload, source_text="example.org_bad/path valid.example/ok"
    )
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == ["https://valid.example/ok"]


def test_encoded_malformed_authority_does_not_support_prefix() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Prefix", url="https://example.org"),
        ExtractedLink(type="Valid", url="https://valid.example/ok"),
    ])
    result = validate_and_normalize_extraction(
        payload, source_text="example.org%5Fbad/path valid.example/ok"
    )
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == ["https://valid.example/ok"]


@pytest.mark.parametrize("suffix", ["é/path", "\\bad/path", "%5Fbad/path"])
def test_malformed_authority_suffix_does_not_support_prefix(suffix: str) -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Prefix", url="https://example.org"),
        ExtractedLink(type="Valid", url="https://valid.example/ok"),
    ])
    result = validate_and_normalize_extraction(
        payload, source_text=f"example.org{suffix} valid.example/ok"
    )
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == ["https://valid.example/ok"]


@pytest.mark.parametrize(
    "delimited",
    [
        "<https://example.org:>",
        "<example.org:>",
        '"https://example.org:"',
        "'https://example.org:'",
        "[Portfolio](https://example.org:)",
        "[Portfolio](https://example.org:).",
    ],
)
def test_delimited_empty_port_authority_does_not_support_prefix(delimited: str) -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Prefix", url="https://example.org"),
        ExtractedLink(type="Malformed", url="https://example.org:"),
        ExtractedLink(type="Valid", url="https://valid.example/ok"),
        ExtractedLink(type="Prose", url="https://prose.example"),
        ExtractedLink(type="Sentence", url="https://sentence.example"),
    ])
    source = f"{delimited} https://valid.example/ok See https://prose.example: details and https://sentence.example."
    result = validate_and_normalize_extraction(payload, source_text=source)
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == [
        "https://valid.example/ok",
        "https://prose.example",
        "https://sentence.example",
    ]
    assert [notice.reason for notice in result.notices] == [
        "unsupported_url_dropped",
        "unsupported_url_dropped",
    ]


def test_schemeless_url_with_at_in_query_is_retained_while_email_is_excluded() -> None:
    payload = ExtractedResume(links=[
        ExtractedLink(type="Query", url="example.org?view=@demo"),
        ExtractedLink(type="Email", url="user@example.org"),
        ExtractedLink(type="Host", url="https://example.org"),
    ])
    result = validate_and_normalize_extraction(
        payload, source_text="Contact user@example.org Portfolio example.org?view=@demo"
    )
    assert result.payload.links is not None
    assert [link.url for link in result.payload.links] == ["https://example.org?view=@demo"]
    assert [notice.reason for notice in result.notices] == [
        "unsupported_url_dropped",
        "unsupported_url_dropped",
    ]
