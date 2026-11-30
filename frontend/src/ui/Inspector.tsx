import type { RunSnapshot } from "../contracts";
import { runStatusView } from "./statusTone";

export interface InspectorProps {
  snapshot: RunSnapshot;
}

function shortId(runId: string): string {
  return runId.slice(0, 8);
}

/**
 * Run facts only. Every block is omitted when its source is absent, so an empty
 * snapshot renders no numbers and nothing is ever filled from a default.
 */
export function Inspector({ snapshot }: InspectorProps) {
  const hasRun = snapshot.run_id !== "";
  const hasProgress = hasRun && snapshot.quota > 0;
  const hasUsage =
    snapshot.usage.calls > 0 ||
    snapshot.usage.prompt_tokens > 0 ||
    snapshot.usage.completion_tokens > 0;
  const progress = hasProgress
    ? Math.round((Math.min(snapshot.processed_count, snapshot.quota) / snapshot.quota) * 100)
    : 0;

  return (
    <aside className="inspector" aria-label="Run inspector">
      {hasRun ? (
        <div className="inspector-block">
          <span className="inspector-label">Run</span>
          <span className="inspector-value">{shortId(snapshot.run_id)}</span>
          <span className="inspector-value">{runStatusView(snapshot.status).label}</span>
          {snapshot.stage ? <span className="inspector-note">{snapshot.stage}</span> : null}
        </div>
      ) : null}

      {hasProgress ? (
        <div className="inspector-block">
          <span className="inspector-label">Progress</span>
          <span className="inspector-value">{`${snapshot.processed_count} / ${snapshot.quota}`}</span>
          <span className="meter" aria-hidden="true">
            <span className="meter-fill" style={{ width: `${progress}%` }} />
          </span>
        </div>
      ) : null}

      {snapshot.current ? (
        <div className="inspector-block">
          <span className="inspector-label">Current job</span>
          <span className="inspector-value">{`${snapshot.current.company} · ${snapshot.current.title}`}</span>
        </div>
      ) : null}

      {snapshot.quality ? (
        <div className="inspector-block">
          <span className="inspector-label">Quality</span>
          <span className="inspector-value">{`${snapshot.quality.score}/100`}</span>
          <span className="inspector-value">
            {snapshot.quality.hard_floors_passed ? "Required checks passed" : "Needs work"}
          </span>
        </div>
      ) : null}

      {hasUsage ? (
        <div className="inspector-block">
          <span className="inspector-label">Usage</span>
          <span className="inspector-value">{`${snapshot.usage.calls} calls`}</span>
          <span className="inspector-value">{`${snapshot.usage.prompt_tokens} prompt`}</span>
          <span className="inspector-value">{`${snapshot.usage.completion_tokens} completion`}</span>
        </div>
      ) : null}

      {snapshot.lost_events > 0 ? (
        <div className="inspector-block">
          <span className="inspector-label">Notice</span>
          <span className="inspector-note">{`${snapshot.lost_events} events not retained`}</span>
        </div>
      ) : null}
    </aside>
  );
}
