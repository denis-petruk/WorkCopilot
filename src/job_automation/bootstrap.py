"""Composition root for the local résumé intake workflow."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from job_automation.candidate.service import CandidateIntakeService, utc_now
from job_automation.config import AppSettings
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.infrastructure.storage.artifact_store import LocalFileArtifactStore
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.llm import LLMPort
from job_automation.shared.llm_trace import TracePublisher


@dataclass(frozen=True, slots=True)
class IntakeContainer:
    service: CandidateIntakeService


def build_intake_container(
    settings: AppSettings,
    *,
    llm_port: LLMPort | None = None,
    trace_publisher: TracePublisher | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> IntakeContainer:
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    grace = settings.artifact_pending_grace_seconds
    service = CandidateIntakeService(
        repository=SQLiteCandidateRepository(database, grace_seconds=grace),
        artifact_store=LocalFileArtifactStore(settings.app_data_root, grace_seconds=grace),
        decoder=LocalDocumentDecoder(max_bytes=settings.max_resume_bytes, max_pages=settings.max_resume_pages),
        extractor=LLMResumeParser(
            llm_port if llm_port is not None else OllamaLLMAdapter(settings, "MODEL_EXTRACT"),
            max_chars=settings.max_extract_chars,
            max_tokens=settings.ollama_num_predict,
            context_limit=settings.llm_num_ctx,
            timeout_s=settings.llm_timeout_s,
            max_retries=settings.max_extract_retries,
            trace_publisher=trace_publisher,
            model_name=settings.model_extract.strip() or "local-extract",
        ),
        max_extract_chars=settings.max_extract_chars,
        clock=clock,
    )
    service.reconcile_orphan_artifacts()
    return IntakeContainer(service)
