import type { RunJobSummary, RunSnapshot } from "../contracts";
import { ScreenFrame } from "../ui/ScreenFrame";
import { StatusPill } from "../ui/StatusPill";
import { decisionView } from "../ui/statusTone";

export interface DoneProps {
  snapshot: RunSnapshot;
  outcome: "applied" | "skipped";
  onStartAnother(): void;
}

function computeMeanQuality(snapshot: RunSnapshot): string {
  const scores = snapshot.job_summaries
    .map((item) => item.quality_score)
    .filter((score): score is number => typeof score === "number");
  if (scores.length > 0) {
    const mean = Math.round(scores.reduce((sum, value) => sum + value, 0) / scores.length);
    return `${mean}/100`;
  }
  return snapshot.quality ? `${snapshot.quality.score}/100` : "not measured";
}

export function Done({ snapshot, outcome, onStartAnother }: DoneProps) {
  const summaries = snapshot.job_summaries;
  const appliedCount =
    summaries.length > 0
      ? summaries.filter((item) => item.decision === "applied").length
      : snapshot.queue.filter((item) => item.decision === "applied").length || (outcome === "applied" ? 1 : 0);
  const skippedCount =
    summaries.length > 0
      ? summaries.filter((item) => item.decision === "skipped").length
      : snapshot.queue.filter((item) => item.decision === "skipped").length;
  const rankedCount = Math.max(snapshot.queue_total, snapshot.queue.length, summaries.length);
  const meanQuality = computeMeanQuality(snapshot);

  return (
    <ScreenFrame
      coordinate="10 / COMPLETE"
      title="Run complete"
      meta={snapshot.status === "cancelled" ? "Cancelled" : "Finished"}
      actions={
        <button type="button" className="primary" data-action="another" onClick={onStartAnother}>
          Start another run
        </button>
      }
    >
      <p>
        {snapshot.status === "cancelled"
          ? `Run cancelled. ${appliedCount} applied · ${skippedCount} skipped · ${rankedCount} ranked.`
          : `${appliedCount} applied · ${skippedCount} skipped · ${rankedCount} ranked.`}
      </p>
      <p>{`Mean quality ${meanQuality}`}</p>
      <p className="faint">
        {`Usage: ${snapshot.usage.calls} calls · ${snapshot.usage.prompt_tokens} prompt · ${snapshot.usage.completion_tokens} completion tokens`}
      </p>

      {summaries.length > 0 ? (
        <div className="table-wrap" role="region" aria-label="Application results" tabIndex={0}>
          <table data-summary-table="true">
            <caption>Application results</caption>
            <thead>
              <tr>
                <th>Company</th>
                <th>Job title</th>
                <th>Fit score</th>
                <th>Outcome</th>
                <th>Document check</th>
                <th>Quality score</th>
                <th>Warnings</th>
              </tr>
            </thead>
            <tbody>
              {summaries.map((item: RunJobSummary, idx: number) => (
                <tr key={`${idx}-${item.company}-${item.title}`}>
                  <td>{item.company}</td>
                  <td>{item.title}</td>
                  <td>{`${item.fit_score}/100`}</td>
                  <td>
                    <StatusPill {...decisionView(item.decision)} decision={item.decision} />
                  </td>
                  <td>
                    {item.audit_passed === null
                      ? "—"
                      : `${item.audit_passed ? "pass" : "fail"}${item.page_count !== null ? ` (${item.page_count}p)` : ""}`}
                  </td>
                  <td>{item.quality_score !== null ? `${item.quality_score}/100` : "—"}</td>
                  <td>{item.warnings.length > 0 ? item.warnings.join("; ") : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </ScreenFrame>
  );
}

export interface LostScreenProps {
  runId: string;
  onStartAnother(): void;
}

export function LostScreen({ runId, onStartAnother }: LostScreenProps) {
  return (
    <ScreenFrame
      coordinate="11 / LOST"
      title="Run lost"
      actions={
        <button type="button" className="primary" data-action="another" onClick={onStartAnother}>
          Start a new run
        </button>
      }
    >
      <p>{`The server no longer has run ${runId}. Start a new run.`}</p>
    </ScreenFrame>
  );
}
