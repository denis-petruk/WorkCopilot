import { useEffect, useState } from "react";
import { artifactUrl } from "../api/client";
import type { Bundle, QualityView, RunAnswer, SubmissionView } from "../contracts";
import { Panel } from "../ui/Panel";
import { ScreenFrame } from "../ui/ScreenFrame";
import { safeHref } from "../ui/safeHref";
import { QualityPanel } from "./QualityPanel";

export interface ReviewProps {
  runId: string;
  submission: SubmissionView;
  fallbackQuality?: QualityView | null;
  fallbackBundle?: Bundle | null;
  error?: string;
  onAnswer(value: RunAnswer): void;
}

export function Review({
  runId,
  submission,
  fallbackQuality = null,
  fallbackBundle = null,
  error = "",
  onAnswer,
}: ReviewProps) {
  const [acked, setAcked] = useState<boolean>(false);
  const [reason, setReason] = useState<string>("");

  useEffect(() => {
    setAcked(false);
    setReason("");
  }, [submission]);

  const quality = submission.quality ?? fallbackQuality;
  const bundle = submission.artifacts ?? fallbackBundle;
  const href = safeHref(submission.job_url);

  function renderPdf(label: string, ref: { artifact_id: string } | null | undefined) {
    if (!ref) {
      return <p className="faint">{`No ${label.toLowerCase()}`}</p>;
    }
    return (
      <iframe
        title={`${label} PDF`}
        src={artifactUrl(runId, ref.artifact_id)}
        className="pdf-frame"
      />
    );
  }

  return (
    <ScreenFrame
      coordinate="08 / REVIEW"
      title="Review before you submit"
      meta={
        <span>
          {`${submission.company || "Unknown company"} · ${submission.title || "Unknown title"}`}
          {href ? (
            <>
              {" · "}
              <a href={href} target="_blank" rel="noopener noreferrer">
                Open posting
              </a>
            </>
          ) : null}
        </span>
      }
    >
      {error ? (
        <div role="alert" className="banner">
          {error}
        </div>
      ) : null}

      {submission.blocked ? (
        <p role="alert" className="banner">
          {`${submission.unanswered_fields[0] ?? "A required question"} blocked the form. Finish it in the browser.`}
        </p>
      ) : null}

      {submission.retry_exhausted ? (
        <p role="alert" className="banner">
          Retry limit reached; review the blanks yourself.
        </p>
      ) : null}

      <div className="row">
        <div>{renderPdf("Résumé", bundle?.resume)}</div>
        <div>{renderPdf("Cover letter", bundle?.cover_letter)}</div>
      </div>

      {submission.audit ? (
        <p className="faint">
          {`Audit: ${submission.audit.page_count} page(s) · ${submission.audit.passed ? "pass" : "fail"}`}
        </p>
      ) : null}

      <QualityPanel quality={quality} />

      {submission.unanswered_fields.length > 0 ? (
        <Panel title="Unanswered" note={`${submission.unanswered_fields.length} left`}>
          <ul>
            {submission.unanswered_fields.map((field, idx) => (
              <li key={`${idx}-${field}`}>{field}</li>
            ))}
          </ul>
        </Panel>
      ) : null}

      {submission.warnings.length > 0 ? (
        <Panel title="Warnings" note={`${submission.warnings.length} noted`}>
          <ul>
            {submission.warnings.map((warning, idx) => (
              <li key={`${idx}-${warning}`}>{warning}</li>
            ))}
          </ul>
        </Panel>
      ) : null}

      <Panel title="Manual submission" note="Required">
        <label className="check-label" htmlFor="ack-submit">
          <input
            id="ack-submit"
            type="checkbox"
            checked={acked}
            onChange={(event) => setAcked(event.target.checked)}
          />
          <span>I submitted this application myself in the browser</span>
        </label>
        <div className="row">
          <button
            type="button"
            className="primary"
            data-action="applied"
            disabled={!acked}
            onClick={() => {
              if (!acked) return;
              onAnswer({ outcome: "applied", acknowledged_manual_submit: true });
            }}
          >
            Mark submitted
          </button>
          <button
            type="button"
            data-action="retry"
            disabled={submission.retry_exhausted}
            onClick={() => onAnswer("retry")}
          >
            Retry form
          </button>
        </div>
        <div className="row">
          <div>
            <label htmlFor="skip-reason">Skip reason (optional)</label>
            <input
              id="skip-reason"
              type="text"
              placeholder="Reason (optional)"
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
          </div>
          <div>
            <button
              type="button"
              data-action="skipped"
              onClick={() =>
                onAnswer({
                  outcome: "skipped",
                  ...(reason.trim() ? { reason: reason.trim() } : {}),
                })
              }
            >
              Skip
            </button>
          </div>
        </div>
      </Panel>
    </ScreenFrame>
  );
}
