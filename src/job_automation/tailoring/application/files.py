"""The files of one tailored posting: the use case shared by the ``run`` command and its benchmark."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date

from job_automation.jobs.domain.models import Job
from job_automation.tailoring.domain.documents import DocumentPair, WriterRaw

ResumeRenderer = Callable[[str], bytes]
LetterRenderer = Callable[..., bytes]  # (letter, resume, *, company, role, today) -> PDF bytes


def document_files(
    pair: DocumentPair, job: Job, *, render_resume: ResumeRenderer, render_letter: LetterRenderer, today: date | None
) -> dict[str, str | bytes]:
    """The files of one tailored posting: the text of each document and its PDF. No letter text, no letter file."""
    resume: dict[str, str | bytes] = {"resume.txt": pair.resume.text, "resume.pdf": render_resume(pair.resume.text)}
    if not pair.letter.text.strip():
        return resume
    letter = render_letter(
        pair.letter.text, pair.resume.text, company=job.posting.company, role=job.posting.title,
        today=today or date.today(),
    )  # fmt: skip
    return {**resume, "letter.txt": pair.letter.text, "letter.pdf": letter}


def writer_raw_files(raw: WriterRaw | None) -> dict[str, str]:
    """``writer_raw.json``: the unmodified draft, the gate revision and the dropped bullets; none on a cache hit."""
    if raw is None:
        return {}
    body = {
        "draft": raw.draft,
        "revision": raw.revision,
        "bullet_drops": [{"position": d.position, "index": d.index, "reason": d.reason} for d in raw.bullet_drops],
    }
    return {"writer_raw.json": json.dumps(body, ensure_ascii=False, indent=2)}
