import type { ReviewJobView, RunAnswer } from "../contracts";
import { Panel } from "../ui/Panel";
import { ScreenFrame } from "../ui/ScreenFrame";
import { safeHref } from "../ui/safeHref";

export interface ApproveProps {
  job: ReviewJobView;
  error?: string;
  onAnswer(value: RunAnswer): void;
}

export function Approve({ job, error = "", onAnswer }: ApproveProps) {
  const href = safeHref(job.job_url);

  return (
    <ScreenFrame
      coordinate="06 / APPROVE"
      title="Review this job"
      meta={`score ${job.score}/100`}
      actions={
        <>
          <button
            type="button"
            className="primary"
            data-action="approve"
            onClick={() => onAnswer({ approved: true })}
          >
            Approve this job
          </button>
          <button type="button" data-action="skip" onClick={() => onAnswer({ approved: false })}>
            Skip
          </button>
        </>
      }
    >
      {error ? (
        <div role="alert" className="banner">
          {error}
        </div>
      ) : null}

      <Panel title="Posting">
        <p>
          <strong>{job.company || "Unknown company"}</strong>
          {` · ${job.title || "Unknown title"}`}
          {href ? (
            <>
              {" · "}
              <a href={href} target="_blank" rel="noopener noreferrer">
                Open posting
              </a>
            </>
          ) : null}
        </p>
      </Panel>

      {job.reasons.length > 0 ? (
        <Panel title="Reasons" note={`${job.reasons.length} noted`}>
          <ul>
            {job.reasons.map((reason, idx) => (
              <li key={`${idx}-${reason}`}>{reason}</li>
            ))}
          </ul>
        </Panel>
      ) : null}
    </ScreenFrame>
  );
}
