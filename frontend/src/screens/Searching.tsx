import type { RunSnapshot } from "../contracts";
import { Panel } from "../ui/Panel";
import { ScreenFrame } from "../ui/ScreenFrame";

export interface SearchingProps {
  snapshot: RunSnapshot;
  error?: string;
  onCancel(): void;
}

export function Searching({ snapshot, error = "", onCancel }: SearchingProps) {
  const { usage, current } = snapshot;

  return (
    <ScreenFrame
      coordinate="02 / WORKING"
      title="Working"
      meta={
        <span aria-live="polite">
          {`${snapshot.processed_count} of ${snapshot.quota} processed · ${snapshot.queue_total} in queue`}
          {snapshot.stage ? ` · ${snapshot.stage}` : ""}
        </span>
      }
      actions={
        <button type="button" data-action="cancel" onClick={onCancel}>
          Cancel run
        </button>
      }
    >
      {error ? (
        <div role="alert" className="banner">
          {error}
        </div>
      ) : null}

      {snapshot.retry_attempt > 0 ? (
        <p data-retry="true">{`Pass ${snapshot.retry_attempt} of 3`}</p>
      ) : null}

      <Panel title="Usage">
        <div className="row">
          <span>{`Calls ${usage.calls}`}</span>
          <span>{`Prompt ${usage.prompt_tokens}`}</span>
          <span>{`Completion ${usage.completion_tokens}`}</span>
        </div>
      </Panel>

      <Panel title="Current job">
        {current ? (
          <p>
            <strong>{current.company}</strong>
            {` · ${current.title}`}
          </p>
        ) : (
          <p className="faint">Preparing the next job</p>
        )}
      </Panel>
    </ScreenFrame>
  );
}
