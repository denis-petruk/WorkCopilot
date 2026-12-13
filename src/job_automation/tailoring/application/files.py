"""The files of one tailored posting: the use case shared by the ``run`` command and its benchmark."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from job_automation.jobs.domain.models import Job
from job_automation.tailoring.application.service import TailoringService
from job_automation.tailoring.domain.documents import DocumentPair

ResumeRenderer = Callable[[str], bytes]
LetterRenderer = Callable[..., bytes]  # (letter, resume, *, company, role, today) -> PDF bytes


def document_files(
    pair: DocumentPair, job: Job, *, render_resume: ResumeRenderer, render_letter: LetterRenderer, today: date | None
) -> dict[str, str | bytes]:
    """The four files of one tailored posting: the text of each document and its PDF."""
    letter = render_letter(
        pair.letter.text, pair.resume.text, company=job.posting.company, role=job.posting.title,
        today=today or date.today(),
    )  # fmt: skip
    return {
        "resume.txt": pair.resume.text,
        "letter.txt": pair.letter.text,
        "resume.pdf": render_resume(pair.resume.text),
        "letter.pdf": letter,
    }


async def tailored_files(
    service: TailoringService, job: Job, *, render_resume: ResumeRenderer, render_letter: LetterRenderer,
    today: date | None = None,
) -> dict[str, str | bytes]:
    """Tailor the posting and return its files (PDFs render before any write); a skipped posting is an error."""
    pair = await service.tailor(job, "advance")
    if pair is None:
        raise ValueError("run:tailoring_skipped")
    return document_files(pair, job, render_resume=render_resume, render_letter=render_letter, today=today)
