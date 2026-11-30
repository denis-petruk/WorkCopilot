"""Single-user LangGraph workflow looping extract -> match -> tailor -> fill one job at a time via Command."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections import deque
from pathlib import Path
from typing import Any, Literal

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.config import get_stream_writer
from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field, ValidationError

from application.discovery import cleanse_and_rank_jobs, parse_search_query
from application.extraction import extract_candidate
from application.form_filler import fill_application_with_retries
from application.matching import match_candidate_to_job
from application.ports import (
    ApplicationPackageRenderer,
    ApplicationStore,
    BrowserFormDriver,
    CacheStore,
    CandidateStore,
    CredentialStore,
    EmailMcpProvisioner,
    JobBoardScraper,
    LLMClient,
    ResumeParser,
    SkippedJobStore,
    VerificationEmailReader,
)
from application.tailoring import QualityFloorError, tailor_application_package
from domain.application import (
    ApplicationRecord,
    EmailMcpConfig,
    EmailSetupStatus,
    ProfileFieldPrompt,
)
from domain.candidate import Candidate
from domain.matching import MatchReport
from domain.search import RankedJob, SearchQuery, SkippedJob
from domain.tailoring import ApplicationPackage
from domain.text import is_http_url

logger = logging.getLogger(__name__)


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")
    return cleaned[:48] or "job"


def _parse_email_mcp_resume(
    decision: Any,
    *,
    candidate_email: str | None,
    status_email: str,
    email_provisioner: EmailMcpProvisioner,
) -> tuple[bool, EmailMcpConfig | None, EmailSetupStatus | None]:
    """Parse user reply to `configure_email_mcp`; return `(skipped, ready_config, retry_status)`."""
    if decision is None or decision is False:
        return True, None, None
    if isinstance(decision, str) and decision.strip().casefold() in {"skip", "s", "no", "n", "false"}:
        return True, None, None

    try:
        override = decision if isinstance(decision, EmailMcpConfig) else EmailMcpConfig.model_validate(decision)
    except ValidationError as exc:
        if isinstance(decision, dict) and isinstance(decision.get("email"), str):
            attempted_email = decision["email"].strip()
        elif isinstance(decision, str) and "@" in decision:
            attempted_email = decision.strip()
        else:
            attempted_email = status_email or candidate_email or ""
        recheck = email_provisioner.inspect(attempted_email or status_email or candidate_email)
        if recheck.ready or not recheck.missing:
            err_msg = exc.errors()[0]["msg"] if exc.errors() else str(exc)
            recheck = recheck.model_copy(
                update={
                    "ready": False,
                    "config": None,
                    "missing": [*recheck.missing, "email_mcp_config"],
                    "instructions": [
                        *recheck.instructions,
                        f"Provide a valid Gmail/iCloud EmailMcpConfig or 'skip' ({err_msg}).",
                    ],
                }
            )
        return False, None, recheck

    recheck = email_provisioner.inspect(candidate_email, override=override)
    if recheck.ready:
        return False, recheck.config or override, None
    return False, None, recheck


def build_default_serde() -> JsonPlusSerializer:
    """Build the default msgpack serializer allowlist without `collections.deque`."""
    return JsonPlusSerializer(
        allowed_msgpack_modules=[
            ("domain.application", "ApplicationRecord"),
            ("domain.application", "EmailMcpConfig"),
            ("domain.application", "EmailSetupStatus"),
            ("domain.application", "EmailVerification"),
            ("domain.application", "FormFillOutcome"),
            ("domain.application", "ProfileFieldPrompt"),
            ("application.orchestrator", "ProperSearchState"),
            ("domain.application", "AuthScreen"),
            ("domain.application", "FieldAnswer"),
            ("domain.application", "FormField"),
            ("domain.application", "FormFillPlan"),
            ("domain.candidate", "Candidate"),
            ("domain.candidate", "CandidateInterestInference"),
            ("domain.candidate", "CandidateDemographics"),
            ("domain.candidate", "Certification"),
            ("domain.candidate", "Education"),
            ("domain.candidate", "Experience"),
            ("domain.candidate", "LearnedFieldAnswer"),
            ("domain.candidate", "Location"),
            ("domain.candidate", "Outcome"),
            ("domain.candidate", "Project"),
            ("domain.candidate", "Skill"),
            ("domain.candidate", "SocialLink"),
            ("domain.candidate", "StoredCandidateProfile"),
            ("domain.candidate", "WorkAuthorization"),
            ("domain.job", "Compensation"),
            ("domain.job", "Job"),
            ("domain.matching", "MatchReport"),
            ("domain.search", "RankedJob"),
            ("domain.search", "SearchQuery"),
            ("domain.search", "SkippedJob"),
            ("domain.tailoring", "ApplicationPackage"),
            ("domain.tailoring", "CoverLetter"),
            ("domain.tailoring", "TailoredResume"),
            ("domain.tailoring", "TailoringDelta"),
            ("domain.tailoring", "TailoringAuditReport"),
            ("domain.tailoring", "ResumeQualityReport"),
            ("domain.tailoring", "MetricBand"),
        ]
    )


class ProperSearchState(BaseModel):
    """State for the 6-node `proper_search` LangGraph workflow (list checkpoint / deque runtime)."""

    resume_path: str | None = None
    query: str = ""
    resume_sha256: str = ""
    new_user: bool = False
    search: SearchQuery | None = None
    results_wanted: int = 10
    quota: int = 5
    output_dir: str = "output"
    auto_fill: bool = False

    candidate: Candidate | None = None
    raw_postings: list[dict[str, Any]] = Field(default_factory=list)
    job_results: list[RankedJob] = Field(default_factory=list)
    ranked_queue: list[RankedJob] = Field(default_factory=list)
    pending_prompts: list[ProfileFieldPrompt] = Field(default_factory=list)
    skipped_profile_keys: list[str] = Field(default_factory=list)
    resume_current_page: bool = False
    authenticated_sites: list[str] = Field(default_factory=list)
    email_config: EmailMcpConfig | None = None
    email_setup_status: EmailSetupStatus | None = None
    email_verification_skipped: bool = False
    processed_count: int = 0
    test_lane: bool = False
    fill_attempt: int = 0
    retry_exhausted: bool = False
    review_blocked: bool = False

    current_ranked: RankedJob | None = None
    current_report: MatchReport | None = None
    current_package: ApplicationPackage | None = None
    pending_skip: SkippedJob | None = None
    unanswered_fields: list[str] = Field(default_factory=list)
    review_decision: Any = None

    applied_urls: list[str] = Field(default_factory=list)
    skipped_urls: list[str] = Field(default_factory=list)


def test_lane_enabled() -> bool:
    """Return whether the synthetic-only test lane is enabled."""
    return os.environ.get("JOB_AGENT_TEST_LANE") == "1"


def build_proper_search_workflow(
    *,
    parser: ResumeParser,
    llm: LLMClient,
    scraper: JobBoardScraper,
    package_renderer: ApplicationPackageRenderer,
    applied_store: ApplicationStore,
    skipped_store: SkippedJobStore,
    browser: BrowserFormDriver | None = None,
    cache: CacheStore | None = None,
    credentials: CredentialStore | None = None,
    email_verifier: VerificationEmailReader | None = None,
    email_provisioner: EmailMcpProvisioner | None = None,
    candidate_store: CandidateStore | None = None,
    checkpointer: Any = None,
) -> Any:
    """Compile the 8-node `proper_search` StateGraph with list-checkpointed `job_results`."""
    test_lane = test_lane_enabled()
    if test_lane:
        from application.fake_ats import FakeAtsBrowser

        if type(browser) is not FakeAtsBrowser:
            raise ValueError("The test lane requires the synthetic FakeAtsBrowser")

    async def prepare_search_node(state: ProperSearchState) -> Command[Literal["select_next", "__end__"]]:
        candidate = state.candidate
        resume_hash = state.resume_sha256
        if candidate is None:
            if not state.resume_path:
                raise ValueError("Provide either `resume_path` or a pre-loaded `candidate`")
            if candidate_store is not None:
                resume_hash = hashlib.sha256(Path(state.resume_path).read_bytes()).hexdigest()
                candidate = candidate_store.load_active(resume_sha256=resume_hash, new_user=state.new_user)
            if candidate is None:
                candidate = await extract_candidate(state.resume_path, parser=parser, llm=llm, cache=cache)
                if candidate_store is not None:
                    candidate_store.save_active(candidate, resume_path=state.resume_path, resume_sha256=resume_hash)
        postings = list(state.raw_postings)
        search = state.search
        query_text = state.query.strip()
        if not postings and is_http_url(query_text):
            if browser is None:
                raise ValueError("Direct job URL requires browser support")
            postings = [await browser.read_job_posting(query_text)]
        else:
            if search is None and (query_text or not postings):
                search = await parse_search_query(state.query, llm=llm, candidate=candidate)

            if not postings and search is not None:
                postings = scraper.scrape(search, results_wanted=state.results_wanted)

        queue: deque[RankedJob] = cleanse_and_rank_jobs(
            postings=postings,
            candidate=candidate,
            applied_store=applied_store,
            skipped_store=skipped_store,
            search=search,
            applied_urls=applied_store.applied_urls(),
            applied_fingerprints=applied_store.applied_fingerprints(),
        )
        next_node: Literal["setup_email_mcp", "__end__"] = "setup_email_mcp" if queue else END
        return Command(
            update={
                "candidate": candidate,
                "resume_sha256": resume_hash,
                "ranked_queue": list(queue),
                "search": search,
                "raw_postings": postings,
                "job_results": list(queue),
                "processed_count": 0,
                "test_lane": test_lane,
            },
            goto=next_node,
        )

    def setup_email_mcp_node(state: ProperSearchState) -> Command[Literal["setup_email_mcp", "select_next"]]:
        if test_lane:
            return Command(update={"email_verification_skipped": True, "email_setup_status": None}, goto="select_next")
        if not state.auto_fill or email_provisioner is None or state.email_verification_skipped or state.email_config:
            return Command(goto="select_next")
        candidate_email = state.candidate.email if state.candidate else None
        if state.email_setup_status is None:
            status = email_provisioner.inspect(candidate_email)
            if status.ready and status.config is not None:
                return Command(update={"email_config": status.config}, goto="select_next")
            return Command(update={"email_setup_status": status}, goto="setup_email_mcp")
        status = state.email_setup_status
        decision = interrupt(
            {
                "stage": "configure_email_mcp",
                "provider": status.provider,
                "resume_email": status.email,
                "missing": status.missing,
                "instructions": status.instructions,
            }
        )
        skipped, config, retry = _parse_email_mcp_resume(
            decision, candidate_email=candidate_email, status_email=status.email, email_provisioner=email_provisioner
        )
        if skipped:
            return Command(update={"email_verification_skipped": True, "email_setup_status": None}, goto="select_next")
        if config is not None:
            return Command(update={"email_config": config, "email_setup_status": None}, goto="select_next")
        return Command(update={"email_setup_status": retry}, goto="setup_email_mcp")

    def select_next_node(
        state: ProperSearchState,
    ) -> Command[Literal["prepare_package", "persist_outcome", "__end__"]]:
        queue: deque[RankedJob] = deque(state.job_results)
        if not queue or state.processed_count >= state.quota or state.candidate is None:
            return Command(
                update={
                    "current_ranked": None,
                    "current_report": None,
                    "current_package": None,
                    "pending_skip": None,
                    "job_results": list(queue),
                },
                goto=END,
            )

        head = queue[0]
        report = match_candidate_to_job(state.candidate, head.job)
        if report.decision == "review" and test_lane:
            approved = True
        elif report.decision == "review":
            decision = interrupt(
                {
                    "stage": "approve_review_job",
                    "company": head.job.company,
                    "title": head.job.title,
                    "job_url": head.canonical_url,
                    "score": head.fit_score,
                    "reasons": report.reasons,
                }
            )
            if isinstance(decision, dict):
                raw_approved = decision.get("approved")
                approved = raw_approved if isinstance(raw_approved, bool) else False
            elif isinstance(decision, bool):
                approved = decision
            else:
                approved = str(decision).strip().casefold() in {"approve", "yes", "y", "true", "1", "apply"}
            if not approved:
                return Command(
                    update={
                        "current_ranked": head,
                        "current_report": report,
                        "current_package": None,
                        "pending_skip": SkippedJob(
                            canonical_url=head.canonical_url,
                            reason="review_declined",
                            detail="User declined review job",
                        ),
                        "job_results": list(queue),
                    },
                    goto="persist_outcome",
                )

        return Command(
            update={
                "current_ranked": head,
                "current_report": report,
                "current_package": None,
                "pending_skip": None,
                "fill_attempt": 0,
                "retry_exhausted": False,
                "review_blocked": False,
                "job_results": list(queue),
            },
            goto="prepare_package",
        )

    async def prepare_package_node(
        state: ProperSearchState,
    ) -> Command[Literal["fill_current_form", "human_review_gate", "persist_outcome"]]:
        if state.candidate is None or state.current_ranked is None or state.current_report is None:
            return Command(goto="persist_outcome")

        head = state.current_ranked
        slug = f"{_slugify(head.job.company)}_{_slugify(head.job.title)}"
        job_dir = Path(state.output_dir).expanduser().absolute() / slug
        try:
            package = await tailor_application_package(
                state.candidate,
                head.job,
                state.current_report,
                llm=llm,
                renderer=package_renderer,
                output_dir=job_dir,
            )
        except QualityFloorError as exc:
            logger.warning("Quality floor skipped %s @ %s: %s", head.job.title, head.job.company, exc)
            return Command(
                update={
                    "current_package": None,
                    "pending_skip": SkippedJob(
                        canonical_url=head.canonical_url,
                        reason="pipeline_error",
                        detail=str(exc),
                    ),
                },
                goto="persist_outcome",
            )
        except Exception as exc:
            logger.warning(
                "Skipping %s @ %s (%s): %s",
                head.job.title,
                head.job.company,
                head.canonical_url,
                exc,
            )
            return Command(
                update={
                    "current_package": None,
                    "pending_skip": SkippedJob(
                        canonical_url=head.canonical_url,
                        reason="pipeline_error",
                        detail=str(exc) or type(exc).__name__,
                    ),
                },
                goto="persist_outcome",
            )

        next_node: Literal["fill_current_form", "human_review_gate"] = (
            "fill_current_form" if (state.auto_fill and browser is not None) else "human_review_gate"
        )
        return Command(
            update={"current_package": package, "pending_skip": None, "unanswered_fields": []},
            goto=next_node,
        )

    async def fill_current_form_node(
        state: ProperSearchState,
    ) -> Command[Literal["human_review_gate", "ask_single_question"]]:
        if state.candidate is None or browser is None or state.current_ranked is None or state.current_package is None:
            return Command(goto="human_review_gate")

        head = state.current_ranked
        pkg = state.current_package
        job_for_fill = head.job if head.job.job_url else head.job.model_copy(update={"job_url": head.canonical_url})
        try:
            outcome = await fill_application_with_retries(
                job_for_fill,
                state.candidate,
                browser=browser,
                llm=llm,
                resume_pdf=str(pkg.resume_pdf),
                cover_letter_pdf=str(pkg.cover_letter_pdf) if pkg.cover_letter_pdf is not None else None,
                credentials=credentials,
                email_verifier=(
                    email_provisioner.build_reader(state.email_config)
                    if email_provisioner and state.email_config
                    else email_verifier
                ),
                account_email_override=state.email_config.email if state.email_config else None,
                skipped_profile_keys=frozenset(state.skipped_profile_keys),
                resume_existing_page=state.resume_current_page,
                on_attempt=lambda attempt: get_stream_writer()({"retry_attempt": attempt}),
            )
            unanswered = list(outcome.record.unanswered_fields)
            blocked = bool(await browser.detect_blocker()) or await browser.detect_auth_screen() is not None
            telemetry = {
                "unanswered_fields": unanswered,
                "fill_attempt": outcome.attempts,
                "retry_exhausted": outcome.retry_exhausted,
                "review_blocked": blocked,
            }
            if outcome.pending_profile_prompts:
                return Command(
                    update={
                        **telemetry,
                        "pending_prompts": outcome.pending_profile_prompts,
                        "resume_current_page": True,
                    },
                    goto="ask_single_question",
                )
        except Exception as exc:
            telemetry = {
                "unanswered_fields": [f"Browser auto-fill error ({exc})"],
                "fill_attempt": 0,
                "retry_exhausted": False,
                "review_blocked": False,
            }

        return Command(update=telemetry, goto="human_review_gate")

    def ask_single_question_node(state: ProperSearchState) -> Command[Literal["fill_current_form"]]:
        if not state.pending_prompts or state.candidate is None:
            return Command(update={"pending_prompts": [], "resume_current_page": True}, goto="fill_current_form")
        prompt = state.pending_prompts[0]
        answer = interrupt(
            {
                "stage": "collect_single_field",
                "prompt": prompt.model_dump(),
                "prompt_index": 1,
                "prompt_total": len(state.pending_prompts),
            }
        )
        skipped = list(state.skipped_profile_keys)
        candidate = state.candidate
        if answer is None or str(answer).strip().casefold() in {"", "skip"}:
            if prompt.key not in skipped:
                skipped.append(prompt.key)
        else:
            candidate = candidate.apply_single_answer(prompt, str(answer))
            if candidate_store is not None and state.resume_path and state.resume_sha256:
                candidate_store.save_active(candidate, resume_path=state.resume_path, resume_sha256=state.resume_sha256)
        return Command(
            update={
                "candidate": candidate,
                "pending_prompts": [],
                "skipped_profile_keys": skipped,
                "resume_current_page": True,
            },
            goto="fill_current_form",
        )

    def human_review_gate_node(state: ProperSearchState) -> Command[Literal["persist_outcome", "fill_current_form"]]:
        head = state.current_ranked
        pkg = state.current_package
        if head is None or pkg is None:
            return Command(goto="persist_outcome")

        decision = interrupt(
            {
                "stage": "review_submission",
                "company": head.job.company,
                "title": head.job.title,
                "job_url": head.canonical_url,
                "unanswered_fields": state.unanswered_fields,
                "warnings": list(pkg.warnings),
                "blocked": state.review_blocked,
                "retry_exhausted": state.retry_exhausted,
                "audit": {"page_count": pkg.audit.page_count, "passed": pkg.audit.passed},
                "quality": pkg.quality.model_dump(mode="json"),
            }
        )
        if str(decision).strip().casefold() in {"retry", "refill", "r"} and state.auto_fill and browser is not None:
            return Command(update={"resume_current_page": True}, goto="fill_current_form")
        return Command(update={"review_decision": decision}, goto="persist_outcome")

    def persist_outcome_node(state: ProperSearchState) -> Command[Literal["select_next", "__end__"]]:
        queue: deque[RankedJob] = deque(state.job_results)
        head = state.current_ranked
        pkg = state.current_package
        processed_count = state.processed_count
        applied_urls = list(state.applied_urls)
        skipped_urls = list(state.skipped_urls)

        if state.pending_skip is not None:
            skipped_store.save(record=state.pending_skip)
            skipped_urls.append(state.pending_skip.canonical_url)
        elif head is not None:
            raw_decision = state.review_decision
            if isinstance(raw_decision, dict):
                outcome = str(raw_decision.get("outcome") or "").strip().casefold()
                reason = str(raw_decision.get("reason") or "").strip()
            else:
                outcome = str(raw_decision or "").strip().casefold()
                reason = ""

            if outcome in {"submitted", "applied", "yes", "y", "approve", "approved"}:
                applied_store.save(
                    ApplicationRecord(
                        job_url=head.canonical_url,
                        company=head.job.company,
                        title=head.job.title,
                        location=head.job.location.display_line,
                        status="applied",
                        resume_pdf=str(pkg.resume_pdf) if pkg is not None else None,
                        cover_letter_pdf=(
                            str(pkg.cover_letter_pdf) if pkg is not None and pkg.cover_letter_pdf is not None else None
                        ),
                    )
                )
                applied_urls.append(head.canonical_url)
                processed_count += 1
            else:
                skip_reason: Literal["duplicate", "obvious_miss", "review_declined", "pipeline_error", "blocked"] = (
                    "blocked" if outcome == "blocked" else "review_declined"
                )
                skipped_store.save(
                    record=SkippedJob(
                        canonical_url=head.canonical_url,
                        reason=skip_reason,
                        detail=reason or f"User outcome: {outcome or 'skip'}",
                    )
                )
                skipped_urls.append(head.canonical_url)

        if queue:
            queue.popleft()

        next_node: Literal["select_next", "__end__"] = (
            "select_next" if (queue and processed_count < state.quota) else END
        )
        return Command(
            update={
                "job_results": list(queue),
                "ranked_queue": list(queue),
                "resume_current_page": False,
                "fill_attempt": 0,
                "retry_exhausted": False,
                "review_blocked": False,
                "skipped_profile_keys": [],
                "processed_count": processed_count,
                "current_ranked": None,
                "current_report": None,
                "current_package": None,
                "pending_skip": None,
                "unanswered_fields": [],
                "review_decision": None,
                "applied_urls": applied_urls,
                "skipped_urls": skipped_urls,
            },
            goto=next_node,
        )

    builder = StateGraph(ProperSearchState)
    builder.add_node("prepare_search", prepare_search_node)
    builder.add_node("setup_email_mcp", setup_email_mcp_node)
    builder.add_node("select_next", select_next_node)
    builder.add_node("prepare_package", prepare_package_node)
    builder.add_node("fill_current_form", fill_current_form_node)
    builder.add_node("ask_single_question", ask_single_question_node)
    builder.add_node("human_review_gate", human_review_gate_node)
    builder.add_node("persist_outcome", persist_outcome_node)
    builder.set_entry_point("prepare_search")

    return builder.compile(checkpointer=checkpointer or MemorySaver(serde=build_default_serde()))
