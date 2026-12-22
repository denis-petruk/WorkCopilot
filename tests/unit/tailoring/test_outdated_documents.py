"""Documents made before the owner last checked the résumé are never sent for a rewrite (synthetic)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.entrypoints import _job_search
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.tailoring.application.service import TailoringService
from job_automation.tailoring.domain.documents import Document, DocumentPair, TailoringError
from tests.support.sample_data import build_candidate, sample_forms_candidate


class _NeverRewrites:
    async def revise(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("old text was sent")


@pytest.mark.parametrize("basis", [None, "1:an-earlier-review"])
def test_an_outdated_document_is_not_rewritten(tmp_path: Path, basis: str | None) -> None:
    candidate = build_candidate(sample_forms_candidate()).model_copy(update={"reviewed_resume_sha256": "now"})
    repository = FileDocumentRepository(tmp_path)
    docs = tuple(
        Document(kind=kind, revision=1, text="old text", flags=(), basis=basis) for kind in ("resume", "letter")
    )
    repository.save("job-1", docs, "digest")
    service = TailoringService(
        port=_NeverRewrites(),  # type: ignore[arg-type]  # never drafts
        repository=repository, candidate=lambda: candidate
    )  # fmt: skip
    stored = repository.latest("job-1")
    assert stored is not None and stored[0].resume.basis == basis
    pair = stored[0]
    assert service.outdated(pair)
    with pytest.raises(TailoringError, match="^tailoring:documents_outdated$"):
        service.check_current(pair.letter)
    current = DocumentPair(
        job_id="job-1",
        resume=pair.resume.model_copy(update={"basis": candidate.review_stamp}),
        letter=pair.letter.model_copy(update={"basis": candidate.review_stamp}),
    )
    assert not service.outdated(current)
    service.check_current(current.letter)
    assert "not sent for a rewrite" in _job_search.flag_text("documents_outdated")
