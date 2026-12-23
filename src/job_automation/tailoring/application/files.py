"""The files of one tailored posting."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from job_automation.jobs.domain.models import Job
from job_automation.tailoring.domain.documents import DocumentPair

ResumeRenderer = Callable[[str], bytes]
LetterRenderer = Callable[..., bytes]  # (letter, resume, *, company, role, today) -> PDF bytes


def document_files(
    pair: DocumentPair, job: Job, *, render_resume: ResumeRenderer, render_letter: LetterRenderer, today: date | None
) -> dict[str, str | bytes]:
    """The text of each document and its PDF."""
    letter = render_letter(
        pair.letter.text, pair.resume.text, company=job.posting.company, role=job.posting.title,
        today=today or date.today(),
    )  # fmt: skip
    return {
        "resume.txt": pair.resume.text, "resume.pdf": render_resume(pair.resume.text),
        "letter.txt": pair.letter.text, "letter.pdf": letter,
    }  # fmt: skip
