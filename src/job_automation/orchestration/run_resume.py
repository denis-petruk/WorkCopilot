"""Restart from a checkpoint: reload what the process held from stored files, by sha256."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from job_automation.forms.application.service import FormCursor
from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    PostingOutcome,
    Scored,
    posting_key,
    tailoring_job,
)
from job_automation.jobs.domain.models import Job, JobModel, MatchResult, ProviderPosting
from job_automation.jobs.ports import PostingScratch, RunSession
from job_automation.orchestration.run_edges import (
    DocRef,
    OutcomeRecord,
)

if TYPE_CHECKING:
    from job_automation.tailoring.domain.documents import DocumentPair

from job_automation.orchestration.run_artifacts import (
    ArtifactMismatch,
    load_json,
    model_of,
)
from job_automation.orchestration.run_context import (
    RunContext,
    folder_key,
)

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


def rehydrate(run: RunContext, state: Mapping[str, Any]) -> None:
    """Restart: an empty scratch is reloaded from stored files by sha256 ref; the form page is reopened."""
    ports = run.ports
    run.begin()
    if ports.on_posting is not None:
        ports.on_posting(None, None)  # a restart holds no posting until one is loaded below
    run.batches.resume_at(state["page_offset"], state["requests_used"])
    run.calls = state["calls"]
    _restore_outcomes(run, state)
    ref = state["batch_ref"]
    if ports.read is None or ref is None:
        return
    run.page = tuple(model_of(ProviderPosting, item) for item in load_json(ports, "", ref))
    current = state["current"]
    scored = _restore_scored(run, state)
    if current is not None:
        run.ranked = scored
    item = next((s for s in scored if s.key == current), None)
    refs = state["docs"].get(current) if current else None
    queue = state["resolve_queue"]
    if item is None and current is not None and state["resolve_mode"] == "ask_current" and queue:
        if folder_key(queue[0]) == current:  # an earlier run's posting
            _rehydrate_earlier(run, state, queue[0])
            return
    if item is None or not refs:
        return  # nothing was tailored yet: the pending node does it
    _restore_documents(run, state, item, refs)


def _restore_scored(run: RunContext, state: Mapping[str, Any]) -> list[Scored]:
    """The postings the run had scored: kept by this process, else rebuilt from their stored artifacts."""
    session, keys, current = run.session, state["batch"], state["current"]
    scored: list[Scored] = []
    for key in dict.fromkeys([*state["ranked"], *([current] if current else [])]):
        scratch = session.scratch(key)
        if scratch is None and key in keys:
            scratch = _stored_scratch(run, state["postings"].get(key, {}), key, keys.index(key))
            if scratch is None:
                continue
            session.keep(key, scratch)
        if scratch is not None:
            scored.append(
                Scored(scratch.index, scratch.posting, scratch.identity, key, scratch.jd, scratch.model, scratch.match)
            )
    return scored


def _stored_scratch(run: RunContext, posting: Mapping[str, Any], key: str, index: int) -> PostingScratch | None:
    ports = run.ports
    files = posting.get("artifacts", {})
    if not {"jd.json", "job.json", "match.json"} <= files.keys():
        return None
    jd = load_json(ports, key, files["jd.json"])["text"]
    model = model_of(JobModel, load_json(ports, key, files["job.json"]))
    match = model_of(MatchResult, load_json(ports, key, files["match.json"]))
    return PostingScratch(index, run.page[index], posting["identity"], jd, model, match)


def _restore_documents(run: RunContext, state: Mapping[str, Any], item: Scored, refs: Sequence[DocRef]) -> None:
    """The tailored posting in progress: its recorded documents, checked by sha256, and the open form's cursor."""
    ports = run.ports
    assert ports.read is not None
    run.active, run.key = item, item.key
    run.job = tailoring_job(item.posting, item.jd, item.model)
    run.pair = ports.stored_pair(run.job.job_id) if ports.stored_pair is not None else None
    check_pair(run.pair, refs)  # the stored pair is the one this run recorded, not another run's revision
    if ports.on_posting is not None:
        ports.on_posting(run.job, run.pair)
    for doc in refs:
        name = doc["relpath"].split("/", 1)[1]
        raw = ports.read(item.key, name)
        if raw is None or hashlib.sha256(raw).hexdigest() != doc["sha256"]:
            raise ArtifactMismatch(f"document sha256 differs from its recorded ref for {doc['relpath']}")
        run.files[name] = raw
        run.revisions[doc["kind"]] = doc["revision"]
        run.documents.append(doc["relpath"])
    run.parked = state["gate"] == "parked"
    run.step, run.stopped = "tailored", "after_tailoring"
    cursor = state["cursor"]
    if cursor is not None and run.session.page(item.key) is not None:  # same process: the page is still open
        run.cursor = FormCursor(
            run.job.job_id,
            cursor["page_index"],
            tuple(cursor["filled_pages"]),
            cursor["phase"],
            cursor["captcha_deadline"],
        )


def _restore_outcomes(run: RunContext, state: Mapping[str, Any]) -> None:
    """The postings settled before the interruption stay in the resumed run's report and counts."""
    for row in state.get("outcomes", []):
        key, status, reasons = row["job_key"], row["outcome"], row["reasons"]
        run.outcomes.append(
            PostingOutcome(
                key=key, last_step=row["step"], status=status,
                reason=(reasons[0] if reasons else "parked") if status == "parked" else None,
            )
        )
        run.handled.add(key)
        run.count(status)
        run.sites[key], run.landed[key] = row.get("form_site", ""), row.get("form_site_landed", "")
        run.documents.extend(doc["relpath"] for doc in state["docs"].get(key, []))


def _rehydrate_earlier(run: RunContext, state: Mapping[str, Any], identity: str) -> None:
    """Restart while an earlier run's parked posting is resolved: rebuild it from its folder (sha256-checked)."""
    ports = run.ports
    store, key = ports.outcomes, folder_key(identity)
    try:
        record = next((r for r in store.parked() if r.job_key == identity), None) if store is not None else None
        if record is None or not record.resumable or ports.earlier is None:
            raise ArtifactMismatch(f"the parked posting to resolve is no longer recorded: {key}")
        kept = earlier_kept(ports, run.session, identity, record.documents)
    except ArtifactMismatch as exc:  # the thread ends: nothing is shown, filled or clicked
        if store is not None:
            store.record(ports.run_id, identity, OutcomeRecord("failed", exc.code, None, run.stamp(), (), key))
        raise
    item, job, pair, files, revisions = kept
    run.kept[identity] = kept
    run.earlier[item.key] = identity
    run.activate(item, job, pair)
    run.files, run.revisions = dict(files), dict(revisions)
    run.documents.extend(doc["relpath"] for doc in record.documents)
    run.parked = state["gate"] == "parked"
    run.step, run.stopped = "tailored", "after_form"
