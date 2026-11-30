"""Browser-facing view models and answer validation; the only payload-to-view path."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from domain.tailoring import METRIC_KEYS

RunStatus = Literal["idle", "running", "waiting", "done", "failed", "cancelled", "lost"]
Stage = Literal["configure_email_mcp", "approve_review_job", "collect_single_field", "review_submission"]
ArtifactKind = Literal["resume", "cover_letter"]


class RunRequest(BaseModel):
    """Exactly what the browser may ask for; unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    resume_id: str = Field(min_length=16, max_length=16, pattern=r"^[a-f0-9]{16}$")
    query: str = Field(default="", max_length=400)
    results_wanted: int = Field(default=10, ge=1, le=50)
    quota: int = Field(default=5, ge=1, le=25)
    auto_fill: bool = True
    new_user: bool = False


class MetricView(BaseModel):
    """One measured metric, safe to render."""

    key: str
    value: float = Field(ge=0.0, le=1.0)
    floor: float = Field(ge=0.0, le=1.0)
    passed: bool
    hard: bool


class QualityView(BaseModel):
    """Measured quality report as displayed to the human at the gate."""

    score: int = Field(ge=0, le=100)
    hard_floors_passed: bool
    metrics: list[MetricView] = Field(min_length=8, max_length=8)
    repair_hints: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_canonical_order(self) -> QualityView:
        if tuple(metric.key for metric in self.metrics) != METRIC_KEYS:
            raise ValueError("QualityView.metrics must be the eight canonical metrics in order")
        return self


class UsageView(BaseModel):
    """Run-local token usage."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


class PreflightView(BaseModel):
    """Local environment readiness reported on Setup."""

    ollama: bool = False
    ollama_detail: str = Field(default="", max_length=300)
    playwright: bool = False
    models: dict[str, str] = Field(default_factory=dict)
    num_ctx: int = 8192
    test_lane: bool = False


class MaintenanceResult(BaseModel):
    """Outcome of an idle-only maintenance action."""

    cleaned: bool = True
    candidate_reset: bool = False


class IcloudPasswordRequest(BaseModel):
    """Write-only request to save an Apple app-specific password into OS Keychain."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    app_password: str = Field(min_length=1, max_length=256, repr=False)

    @field_validator("email")
    @classmethod
    def require_valid_email(cls, value: str) -> str:
        cleaned = value.strip()
        if "@" not in cleaned or any(ch.isspace() for ch in cleaned):
            raise ValueError("A valid email address is required")
        return cleaned

    @field_validator("app_password")
    @classmethod
    def require_non_blank_password(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("iCloud app-specific password must not be empty")
        return cleaned


class GmailOAuthKeysRequest(BaseModel):
    """Write-only request to stage Google OAuth desktop/web client JSON into ~/.gmail-mcp/."""

    model_config = ConfigDict(extra="forbid")

    oauth_keys_json: str = Field(min_length=1, max_length=65_536, repr=False)


class EmailSetupResult(BaseModel):
    """Redacted readiness status returned after Gmail OAuth staging or authorization."""

    ready: bool = False
    provider: str = ""
    missing: list[str] = Field(default_factory=list)
    instructions: list[str] = Field(default_factory=list)


class RunJobSummary(BaseModel):
    """Per-job outcome and tailoring audit summary for the Done screen."""

    company: str = ""
    title: str = ""
    fit_score: int = Field(default=0, ge=0, le=100)
    decision: Literal["queued", "applied", "skipped"] = "skipped"
    audit_passed: bool | None = None
    page_count: int | None = None
    quality_score: int | None = Field(default=None, ge=0, le=100)
    warnings: list[str] = Field(default_factory=list)


class ArtifactRef(BaseModel):
    """Opaque artifact handle; never a path."""

    artifact_id: str = Field(min_length=22, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
    filename: str = Field(min_length=1, max_length=200)
    kind: ArtifactKind

    @field_validator("filename")
    @classmethod
    def require_basename(cls, value: str) -> str:
        if "/" in value or "\\" in value or ".." in value or value in {".", ""}:
            raise ValueError("Artifact filename must be a plain basename")
        return value


class Bundle(BaseModel):
    """Résumé plus optional cover letter."""

    resume: ArtifactRef
    cover_letter: ArtifactRef | None = None


class QueueRowView(BaseModel):
    """One ranked queue row; decisions are text, never colour alone."""

    rank: int = Field(ge=1, le=500)
    company: str = ""
    title: str = ""
    score: int = Field(default=1, ge=1, le=100)
    decision: Literal["queued", "applied", "skipped"] = "queued"


class CurrentJobView(BaseModel):
    """The job currently being processed."""

    company: str = ""
    title: str = ""
    job_url: str = ""

    @field_validator("company", "title", mode="before")
    @classmethod
    def sanitize_text(cls, value: Any) -> str:
        return _text(value)

    @field_validator("job_url", mode="before")
    @classmethod
    def sanitize_job_url(cls, value: Any) -> str:
        return _http_url(value)


class AuditView(BaseModel):
    """One-page audit result."""

    page_count: int = Field(ge=0, le=10)
    passed: bool


class ReviewJobView(BaseModel):
    """Approval card for a review-decision job."""

    company: str = ""
    title: str = ""
    job_url: str = ""
    score: int = 0
    reasons: list[str] = Field(default_factory=list)


class FieldPromptView(BaseModel):
    """One profile question, without its selector."""

    key: str
    label: str
    field_type: str
    options: list[str] = Field(default_factory=list)
    country_code: Literal["CA", "US"] | None = None
    prompt_index: int = Field(default=1, ge=1)
    prompt_total: int = Field(default=1, ge=1)


class EmailMcpView(BaseModel):
    """Email MCP setup card."""

    provider: str
    resume_email: str = ""
    missing: list[str] = Field(default_factory=list)
    instructions: list[str] = Field(default_factory=list)


class SubmissionView(BaseModel):
    """The human review card; the app has no Submit capability."""

    company: str = ""
    title: str = ""
    job_url: str = ""
    unanswered_fields: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    blocked: bool = False
    retry_exhausted: bool = False
    audit: AuditView | None = None
    quality: QualityView | None = None
    artifacts: Bundle | None = None


class InterruptView(BaseModel):
    """Stage-specific interrupt payload with every unsafe key dropped."""

    interrupt_id: str = ""
    seq: int = 0
    stage: Stage
    approve_review_job: ReviewJobView | None = None
    collect_single_field: FieldPromptView | None = None
    configure_email_mcp: EmailMcpView | None = None
    review_submission: SubmissionView | None = None


class RunSnapshot(BaseModel):
    """Coarse run state for the browser; no paths, prompts, or secrets."""

    run_id: str
    status: RunStatus = "idle"
    stage: str = ""
    queue_total: int = 0
    processed_count: int = 0
    quota: int = 5
    retry_attempt: int = Field(default=0, ge=0, le=3)
    retry_exhausted: bool = False
    test_lane: bool = False
    current: CurrentJobView | None = None
    queue: list[QueueRowView] = Field(default_factory=list, max_length=500)
    pending: InterruptView | None = None
    quality: QualityView | None = None
    usage: UsageView = Field(default_factory=UsageView)
    lost_events: int = 0
    job_summaries: list[RunJobSummary] = Field(default_factory=list)
    error_message: str = Field(default="", max_length=300)


_MAX_TEXT = 200
_MAX_LIST = 20


def _text(value: Any, limit: int = _MAX_TEXT) -> str:
    """Coerce one payload value to a bounded plain string."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _text_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [text for item in value[:_MAX_LIST] if (text := _text(item))]


def _http_url(value: Any) -> str:
    """Accept only absolute http(s) URLs; never javascript: or data:."""
    raw = _text(value, 500)
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return raw


def _quality(value: Any) -> QualityView | None:
    if not isinstance(value, Mapping):
        return None
    try:
        metrics = [
            {
                "key": _text(metric.get("key"), 40),
                "value": float(metric.get("value", 0)),
                "floor": float(metric.get("floor", 0)),
                "passed": bool(metric.get("passed")),
                "hard": bool(metric.get("hard")),
            }
            for metric in value.get("metrics", [])[:8]
            if isinstance(metric, Mapping)
        ]
        return QualityView(
            score=int(value.get("quality_score", value.get("score", 0))),
            hard_floors_passed=bool(value.get("hard_floors_passed")),
            metrics=metrics,
            repair_hints=_text_list(value.get("repair_hints")),
        )
    except (TypeError, ValueError):
        return None


def _bundle(value: Any) -> Bundle | None:
    if not isinstance(value, Mapping):
        return None
    try:
        resume = value.get("resume")
        cover = value.get("cover_letter")
        return Bundle(
            resume=ArtifactRef.model_validate(resume),
            cover_letter=ArtifactRef.model_validate(cover) if cover is not None else None,
        )
    except (TypeError, ValueError):
        return None


def _positive_int(value: Any, default: int = 1) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= 1 else default


def interrupt_payload_to_view(payload: Mapping[str, Any]) -> InterruptView:
    """Convert one graph interrupt payload into a sanitized stage view."""
    stage = payload.get("stage")
    if stage not in {"configure_email_mcp", "approve_review_job", "collect_single_field", "review_submission"}:
        raise ValueError("Unknown interrupt stage")
    base = {"interrupt_id": _text(payload.get("interrupt_id"), 64), "seq": int(payload.get("seq") or 0), "stage": stage}
    if stage == "approve_review_job":
        return InterruptView(
            **base,
            approve_review_job=ReviewJobView(
                company=_text(payload.get("company")),
                title=_text(payload.get("title")),
                job_url=_http_url(payload.get("job_url")),
                score=int(payload.get("score") or 0),
                reasons=_text_list(payload.get("reasons")),
            ),
        )
    if stage == "collect_single_field":
        prompt = payload.get("prompt")
        if not isinstance(prompt, Mapping):
            raise ValueError("collect_single_field requires a prompt")
        prompt_index = _positive_int(payload.get("prompt_index"), 1)
        prompt_total = max(prompt_index, _positive_int(payload.get("prompt_total"), 1))
        return InterruptView(
            **base,
            collect_single_field=FieldPromptView(
                key=_text(prompt.get("key"), 80),
                label=_text(prompt.get("label")),
                field_type=_text(prompt.get("field_type"), 20),
                options=_text_list(prompt.get("options")),
                country_code=prompt.get("country_code") if prompt.get("country_code") in {"CA", "US"} else None,
                prompt_index=prompt_index,
                prompt_total=prompt_total,
            ),
        )
    if stage == "configure_email_mcp":
        return InterruptView(
            **base,
            configure_email_mcp=EmailMcpView(
                provider=_text(payload.get("provider"), 20),
                resume_email=_text(payload.get("resume_email")),
                missing=_text_list(payload.get("missing")),
                instructions=_text_list(payload.get("instructions")),
            ),
        )
    return InterruptView(
        **base,
        review_submission=SubmissionView(
            company=_text(payload.get("company")),
            title=_text(payload.get("title")),
            job_url=_http_url(payload.get("job_url")),
            unanswered_fields=_text_list(payload.get("unanswered_fields")),
            warnings=_text_list(payload.get("warnings")),
            blocked=bool(payload.get("blocked")),
            retry_exhausted=bool(payload.get("retry_exhausted")),
            audit=AuditView.model_validate(payload.get("audit")) if isinstance(payload.get("audit"), Mapping) else None,
            quality=_quality(payload.get("quality")),
            artifacts=_bundle(payload.get("artifacts")),
        ),
    )


def parse_run_answer(stage: str, value: Any) -> Any:
    """Validate a browser answer against its stage and return the graph-safe value."""
    if stage == "configure_email_mcp":
        if value == "skip":
            return "skip"
        if not isinstance(value, Mapping):
            raise ValueError("Email setup answer must be an object or 'skip'")
        provider = value.get("provider")
        email = value.get("email")
        if provider not in {"gmail", "icloud"} or not isinstance(email, str) or "@" not in email:
            raise ValueError("Email setup requires provider gmail/icloud and a valid email")
        return {"provider": provider, "email": email[:200]}
    if stage == "approve_review_job":
        if not isinstance(value, Mapping) or not isinstance(value.get("approved"), bool):
            raise ValueError("Review-job answer requires a boolean approved")
        return {"approved": value["approved"]}
    if stage == "collect_single_field":
        if value == "skip":
            return "skip"
        if not isinstance(value, Mapping) or not isinstance(value.get("value"), str):
            raise ValueError("Field answer requires a string value or 'skip'")
        answer = value["value"].strip()
        if not answer or len(answer) > 500:
            raise ValueError("Field answer must be 1..500 characters")
        return answer
    if stage == "review_submission":
        if value == "retry":
            return "retry"
        if not isinstance(value, Mapping):
            raise ValueError("Submission answer must be an object or 'retry'")
        outcome = value.get("outcome")
        if outcome == "applied":
            if value.get("acknowledged_manual_submit") is not True:
                raise ValueError("Applied requires acknowledged_manual_submit: true")
            return {"outcome": "applied", "acknowledged_manual_submit": True}
        if outcome in {"skipped", "blocked"}:
            reason = value.get("reason")
            return {"outcome": outcome, **({"reason": _text(reason, 300)} if reason else {})}
        raise ValueError("Submission outcome must be applied, skipped, blocked, or 'retry'")
    raise ValueError("Unknown interrupt stage")
