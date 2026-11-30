import type { QueueRowView } from "../contracts";
import { ScreenFrame } from "../ui/ScreenFrame";
import { StatusPill } from "../ui/StatusPill";
import { decisionView } from "../ui/statusTone";

export interface QueueProps {
  rows: readonly QueueRowView[];
  onSelectJob(rank: number): void;
}

export function Queue({ rows, onSelectJob }: QueueProps) {
  return (
    <ScreenFrame
      coordinate="04 / QUEUE"
      title="Ranked jobs"
      meta={
        <span aria-live="polite">
          {`${rows.length} jobs ranked`}
        </span>
      }
    >
      <div className="table-wrap" role="region" aria-label="Ranked jobs" tabIndex={0}>
        <table>
          <caption>Ranked jobs</caption>
          <thead>
            <tr>
              <th>Rank</th>
              <th>Job</th>
              <th>Fit score</th>
              <th>Status</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.rank} data-key={String(row.rank)}>
                <td data-cell="rank">{row.rank}</td>
                <td>
                  <span data-cell="job">{`${row.company} · ${row.title}`}</span>
                  <span
                    className="score-rule"
                    role="img"
                    aria-label={`Fit score ${row.score} of 100`}
                    data-score={String(row.score)}
                  />
                </td>
                <td data-cell="score">{`${row.score}/100`}</td>
                <td>
                  <StatusPill {...decisionView(row.decision)} decision={row.decision} />
                </td>
                <td>
                  <button
                    type="button"
                    data-action="select"
                    data-rank={String(row.rank)}
                    aria-label={`Open workspace for ${row.company} ${row.title}`}
                    onClick={() => onSelectJob(row.rank)}
                  >
                    Open
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </ScreenFrame>
  );
}
