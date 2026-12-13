"""Stage 25 résumé sections: certification descriptions (S25-02) and the Languages section (S25-03)."""

from __future__ import annotations

from job_automation.tailoring.domain.documents import (
    EvidenceCredential,
    EvidenceHeader,
    ResumeParts,
    TailoringFacts,
    format_credential_line,
    render_resume,
)


def _facts(
    *,
    certifications: tuple[EvidenceCredential, ...] = (),
    spoken_languages: tuple[str, ...] = (),
) -> TailoringFacts:
    return TailoringFacts(
        header=(),
        education=("Uni, BSc",),
        positions=(),
        skills=(),
        contact=EvidenceHeader(name="Mina Example"),
        certifications=certifications,
        coursework=("Data Systems",),
        spoken_languages=spoken_languages,
    )


_PARTS = ResumeParts(summary="S", positions=())


def test_certification_line_with_description() -> None:
    """S25-02 happy"""
    cert = EvidenceCredential(name="AWS SAA", issuer="Amazon", date="May 2023", description="Associate level")
    assert format_credential_line(cert) == "AWS SAA — Amazon, May 2023: Associate level"
    text = render_resume(_facts(certifications=(cert,)), _PARTS)
    assert "AWS SAA — Amazon, May 2023: Associate level" in text.splitlines()


def test_certification_line_without_description() -> None:
    """S25-02 failure: no trailing ':' or ',' when parts are absent"""
    cert = EvidenceCredential(name="PMP", issuer=None, date="May 2023", description=None)
    line = format_credential_line(cert)
    assert "PMP" in line and "May 2023" in line
    assert not line.endswith((":", ","))
    assert ":" not in line
    no_issuer_no_date = format_credential_line(EvidenceCredential(name="CISSP"))
    assert no_issuer_no_date == "CISSP"


def test_certification_description_newlines_collapsed() -> None:
    """S25-02 failure: newlines in the description cannot inject a section"""
    cert = EvidenceCredential(name="PMP", issuer="PMI", date="May 2023", description="Level\n## Hacked")
    line = format_credential_line(cert)
    assert "\n" not in line and "Level ## Hacked" in line
    lines = render_resume(_facts(certifications=(cert,)), _PARTS).splitlines()
    assert not any(item.startswith("## Hacked") for item in lines)
    assert lines.count("## Certifications") == 1
    assert "## Hacked" not in lines


def test_languages_section_after_education() -> None:
    """S25-03 happy"""
    text = render_resume(
        _facts(spoken_languages=("English (native)", "French (intermediate)")),
        _PARTS,
    )
    lines = text.splitlines()
    edu = lines.index("## Education")
    lang = lines.index("## Languages")
    assert lang > edu
    assert lines[lang + 1] == "English (native) · French (intermediate)"
    assert "Languages:" not in text[text.index("## Education") : text.index("## Languages")]


def test_no_languages_section_when_none() -> None:
    """S25-03 failure"""
    text = render_resume(_facts(spoken_languages=()), _PARTS)
    assert "## Languages" not in text
    assert "Languages:" not in text
