"""Phase 17-18: request/snapshot/artifact/quality views and interrupt-answer validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from support.quality_fixtures import golden_report

from presentation.web_contracts import (
    ArtifactRef,
    Bundle,
    CurrentJobView,
    EmailSetupResult,
    FieldPromptView,
    GmailOAuthKeysRequest,
    IcloudPasswordRequest,
    MaintenanceResult,
    PreflightView,
    QualityView,
    RunJobSummary,
    RunRequest,
    RunSnapshot,
    UsageView,
    interrupt_payload_to_view,
    parse_run_answer,
)


def test_run_request_defaults_and_bounds() -> None:
    request = RunRequest(resume_id="0123456789abcdef")
    assert (request.query, request.results_wanted, request.quota) == ("", 10, 5)
    assert request.auto_fill is True and request.new_user is False
    with pytest.raises(ValidationError):
        RunRequest(resume_id="0123456789abcde")
    with pytest.raises(ValidationError):
        RunRequest(resume_id="0123456789abcdef", results_wanted=0)
    with pytest.raises(ValidationError):
        RunRequest(resume_id="0123456789abcdef", quota=26)


@pytest.mark.parametrize("field", ["test_lane", "headless", "output_dir"])
def test_run_request_forbids_transport_overrides(field: str) -> None:
    with pytest.raises(ValidationError):
        RunRequest.model_validate({"resume_id": "0123456789abcdef", field: True})


@pytest.mark.parametrize("filename", ["../secret.pdf", "/etc/passwd", "a\\b.pdf", "..", "."])
def test_artifact_filename_must_be_basename(filename: str) -> None:
    with pytest.raises(ValidationError):
        ArtifactRef(artifact_id="a" * 22, filename=filename, kind="resume")


def test_artifact_and_bundle() -> None:
    resume = ArtifactRef(artifact_id="a" * 22, filename="resume.pdf", kind="resume")
    bundle = Bundle(resume=resume)
    assert bundle.cover_letter is None
    with pytest.raises(ValidationError):
        ArtifactRef(artifact_id="short", filename="resume.pdf", kind="resume")


def test_quality_view_uses_canonical_order() -> None:
    report = golden_report()
    view = QualityView(
        score=report.quality_score,
        hard_floors_passed=report.hard_floors_passed,
        metrics=[metric.model_dump() for metric in report.metrics],
        repair_hints=[],
    )
    assert [metric.key for metric in view.metrics][0] == "truthfulness"
    metrics = [metric.model_dump() for metric in report.metrics]
    metrics[0], metrics[1] = metrics[1], metrics[0]
    with pytest.raises(ValidationError):
        QualityView(score=100, hard_floors_passed=True, metrics=metrics)


def test_snapshot_defaults_and_usage() -> None:
    snapshot = RunSnapshot(run_id="r" * 22)
    assert snapshot.status == "idle"
    assert snapshot.usage == UsageView()
    assert snapshot.pending is None


def test_snapshot_shape_is_pinned() -> None:
    literals = json.loads((Path(__file__).parent / "support" / "contract_literals.json").read_text(encoding="utf-8"))
    generated = RunSnapshot(run_id="r" * 22).model_dump(mode="json")
    generated.pop("run_id")
    assert generated == literals["snapshot_defaults"]


def _quality_payload() -> dict[str, object]:
    report = golden_report()
    return {
        "quality_score": 100,
        "hard_floors_passed": True,
        "metrics": [metric.model_dump() for metric in report.metrics],
        "repair_hints": [],
    }


def test_interrupt_views_drop_paths_selectors_and_unknown_keys() -> None:
    review = interrupt_payload_to_view(
        {
            "stage": "review_submission",
            "interrupt_id": "i1",
            "seq": 4,
            "company": "Cedar Labs",
            "title": "Analyst",
            "job_url": "https://example.test/job",
            "unanswered_fields": ["Question?"],
            "warnings": ["w"],
            "blocked": True,
            "retry_exhausted": True,
            "audit": {"page_count": 1, "passed": True},
            "quality": _quality_payload(),
            "paths": {"resume_pdf": "/Users/secret/resume.pdf"},
            "token": "secret-token",
            "artifacts": {
                "resume": {"artifact_id": "a" * 22, "filename": "resume.pdf", "kind": "resume"}
            },
        }
    )
    assert review.review_submission is not None
    dumped = review.model_dump_json()
    assert "/Users/secret" not in dumped and "secret-token" not in dumped
    assert review.seq == 4

    field = interrupt_payload_to_view(
        {
            "stage": "collect_single_field",
            "prompt": {
                "key": "notice",
                "label": "Notice period",
                "field_type": "text",
                "options": [],
                "selector": "#secret-selector",
            },
        }
    )
    assert field.collect_single_field is not None
    assert "#secret-selector" not in field.model_dump_json()

    email = interrupt_payload_to_view(
        {"stage": "configure_email_mcp", "provider": "gmail", "resume_email": "a@b.test", "missing": ["x"]}
    )
    assert email.configure_email_mcp is not None

    job = interrupt_payload_to_view(
        {"stage": "approve_review_job", "company": "C", "title": "T", "job_url": "javascript:alert(1)"}
    )
    assert job.approve_review_job is not None
    assert job.approve_review_job.job_url == ""


def test_unknown_stage_is_rejected() -> None:
    with pytest.raises(ValueError):
        interrupt_payload_to_view({"stage": "submit_application"})


def test_answer_matrix() -> None:
    assert parse_run_answer("configure_email_mcp", "skip") == "skip"
    assert parse_run_answer("configure_email_mcp", {"provider": "gmail", "email": "a@b.test"})["email"] == "a@b.test"
    assert parse_run_answer("approve_review_job", {"approved": False}) == {"approved": False}
    assert parse_run_answer("collect_single_field", {"value": " 30 days "}) == "30 days"
    assert parse_run_answer("collect_single_field", "skip") == "skip"
    assert parse_run_answer("review_submission", "retry") == "retry"
    assert parse_run_answer(
        "review_submission", {"outcome": "applied", "acknowledged_manual_submit": True}
    ) == {"outcome": "applied", "acknowledged_manual_submit": True}
    assert parse_run_answer("review_submission", {"outcome": "skipped", "reason": "not a fit"})["outcome"] == "skipped"


@pytest.mark.parametrize(
    ("stage", "value"),
    [
        ("configure_email_mcp", {"provider": "yahoo", "email": "a@b.test"}),
        ("approve_review_job", {"approved": "yes"}),
        ("collect_single_field", {"value": "x" * 501}),
        ("collect_single_field", {"value": ""}),
        ("review_submission", {"outcome": "applied"}),
        ("review_submission", {"outcome": "submitted", "acknowledged_manual_submit": True}),
        ("unknown", "skip"),
    ],
)
def test_invalid_answers_are_rejected(stage: str, value: object) -> None:
    with pytest.raises(ValueError):
        parse_run_answer(stage, value)


def test_phase2_contract_models_and_prompt_indices() -> None:
    preflight = PreflightView(
        ollama=True,
        ollama_detail="ok",
        playwright=True,
        models={"MODEL_EXTRACT": "qwen3:14b"},
        num_ctx=8192,
        test_lane=False,
    )
    assert preflight.ollama is True and preflight.models["MODEL_EXTRACT"] == "qwen3:14b"

    cleaned = MaintenanceResult(cleaned=True, candidate_reset=False)
    assert cleaned.cleaned is True and cleaned.candidate_reset is False

    summary = RunJobSummary(
        company="Cedar Labs",
        title="Data Analyst",
        fit_score=88,
        decision="applied",
        audit_passed=True,
        page_count=1,
        quality_score=94,
        warnings=["minor warning"],
    )
    snap = RunSnapshot(run_id="r" * 22, job_summaries=[summary], error_message="x" * 300)
    assert snap.job_summaries[0].company == "Cedar Labs"
    assert len(snap.error_message) == 300
    with pytest.raises(ValidationError):
        RunSnapshot(run_id="r" * 22, error_message="x" * 301)

    default_field = FieldPromptView(key="k", label="L", field_type="text")
    assert (default_field.prompt_index, default_field.prompt_total) == (1, 1)

    parsed = interrupt_payload_to_view(
        {
            "stage": "collect_single_field",
            "prompt": {"key": "k", "label": "Question", "field_type": "text"},
            "prompt_index": 2,
            "prompt_total": 5,
        }
    )
    assert parsed.collect_single_field is not None
    assert (parsed.collect_single_field.prompt_index, parsed.collect_single_field.prompt_total) == (2, 5)


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("https://example.test/jobs/1", "https://example.test/jobs/1"),
        ("http://127.0.0.1:8765/job", "http://127.0.0.1:8765/job"),
        ("javascript:alert(1)", ""),
        ("data:text/html,<script>alert(1)</script>", ""),
        ("file:///etc/passwd", ""),
    ],
)
def test_current_job_view_sanitizes_url_company_and_title(raw_url: str, expected: str) -> None:
    view = CurrentJobView(
        company="  Cedar \n\t Labs  " + ("A" * 250),
        title="  Senior \r\n Analyst  ",
        job_url=raw_url,
    )
    assert view.job_url == expected
    assert "\n" not in view.company and "\t" not in view.company
    assert len(view.company) == 200
    assert view.title == "Senior Analyst"


def test_email_setup_contracts_and_secret_repr_safety() -> None:
    req = IcloudPasswordRequest(email=" user@icloud.com ", app_password="abcd-efgh-ijkl-mnop")
    assert req.email == "user@icloud.com"
    assert req.app_password == "abcd-efgh-ijkl-mnop"
    assert "abcd-efgh-ijkl-mnop" not in repr(req)

    with pytest.raises(ValidationError):
        IcloudPasswordRequest.model_validate(
            {"email": "user@icloud.com", "app_password": "abcd-efgh-ijkl-mnop", "extra": "nope"}
        )
    with pytest.raises(ValidationError):
        IcloudPasswordRequest(email="not-an-email", app_password="abcd-efgh-ijkl-mnop")
    with pytest.raises(ValidationError):
        IcloudPasswordRequest(email="user@icloud.com", app_password="   ")
    with pytest.raises(ValidationError):
        IcloudPasswordRequest(email="user@icloud.com", app_password="x" * 257)

    keys = GmailOAuthKeysRequest(oauth_keys_json='{"installed":{"client_secret":"GOCSPX-abc"}}')
    assert "GOCSPX-abc" not in repr(keys)
    with pytest.raises(ValidationError):
        GmailOAuthKeysRequest.model_validate({"oauth_keys_json": "{}", "dest_path": "/tmp/evil"})
    with pytest.raises(ValidationError):
        GmailOAuthKeysRequest(oauth_keys_json="x" * 65_537)
    with pytest.raises(ValidationError):
        GmailOAuthKeysRequest(oauth_keys_json="")

    result = EmailSetupResult(
        ready=False,
        provider="gmail",
        missing=["gmail_oauth_token"],
        instructions=["Authorize Gmail OAuth."],
    )
    assert result.ready is False and result.provider == "gmail"
    assert result.missing == ["gmail_oauth_token"]
