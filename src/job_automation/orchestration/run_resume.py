"""Reopen a posting parked by an earlier run: reload it from that run's stored files, by sha256."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import TYPE_CHECKING

from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    Scored,
    posting_key,
    tailoring_job,
)
from job_automation.jobs.domain.models import Job, JobModel, MatchResult, ProviderPosting
from job_automation.jobs.ports import PostingScratch, RunSession
from job_automation.orchestration.run_edges import DocRef

if TYPE_CHECKING:
    from job_automation.tailoring.domain.documents import DocumentPair

from job_automation.orchestration.run_artifacts import (
    ArtifactMismatch,
    model_of,
)
from job_automation.orchestration.run_context import folder_key

_EARLIER_BATCHES = 50  # batch-<n>.json files looked at in an earlier run folder (n is the request count)


def earlier_kept(
    ports: PipelinePorts, session: RunSession, identity: str, docs: Sequence[DocRef]
) -> tuple[Scored, Job, DocumentPair | None, dict[str, str | bytes], dict[str, int]]:
    """Rebuild a parked posting of an earlier run from its stored folder and recorded documents.

    Every recorded document is verified by its sha256; a missing or changed file is refused (fail-closed).
    """
    reader, key = ports.earlier, folder_key(identity)
    assert reader is not None

    def need(relpath: str) -> bytes:
        raw = reader(identity, relpath)
        if raw is None:
            raise ArtifactMismatch(f"artifact missing: {relpath}")
        return raw

    files: dict[str, str | bytes] = {}
    revisions: dict[str, int] = {}
    for doc in docs:
        raw = need(doc["relpath"])
        if hashlib.sha256(raw).hexdigest() != doc["sha256"]:
            raise ArtifactMismatch(f"document sha256 differs from its recorded ref for {doc['relpath']}")
        files[doc["relpath"].split("/", 1)[1]] = raw
        revisions[doc["kind"]] = doc["revision"]
    jd = json.loads(need(f"{key}/jd.json"))["text"]
    model = model_of(JobModel, json.loads(need(f"{key}/job.json")))
    match = model_of(MatchResult, json.loads(need(f"{key}/match.json")))
    found: tuple[int, ProviderPosting] | None = None
    for number in range(1, _EARLIER_BATCHES + 1):
        stored = reader(identity, f"batch-{number}.json")
        if stored is None:
            continue
        page = [model_of(ProviderPosting, item) for item in json.loads(stored)]
        found = next(((i, p) for i, p in enumerate(page) if posting_key(p) == identity), None)
        if found is not None:
            break
    if found is None:
        raise ArtifactMismatch(f"posting missing from the stored pages of its run: {key}")
    index, posting = found
    job = tailoring_job(posting, jd, model)
    pair = ports.stored_pair(job.job_id) if ports.stored_pair is not None else None
    if pair is None:
        raise ArtifactMismatch(f"recorded document pair missing for {key}")
    check_pair(pair, docs)  # another run's newer revision is never shown or filled
    session.keep(key, PostingScratch(index, posting, identity, jd, model, match))  # the driver confirms identity by it
    return Scored(index, posting, identity, key, jd, model, match), job, pair, files, revisions


def check_pair(pair: DocumentPair | None, docs: Sequence[DocRef]) -> None:
    """The pair shown and filled must be the texts this run recorded (resume.txt, letter.txt sha256): fail-closed."""
    if pair is None:
        return
    texts = {"resume.txt": pair.resume.text, "letter.txt": pair.letter.text}
    for doc in docs:
        name = doc["relpath"].split("/", 1)[-1]
        if name in texts and hashlib.sha256(texts[name].encode("utf-8")).hexdigest() != doc["sha256"]:
            raise ArtifactMismatch(f"stored document pair differs from the recorded ref for {doc['relpath']}")
