import type { QualityView } from "../contracts";
import { Panel } from "../ui/Panel";

export interface QualityPanelProps {
  quality: QualityView | null;
}

export function QualityPanel({ quality }: QualityPanelProps) {
  if (!quality) {
    return <p className="faint">No quality report for this job</p>;
  }

  return (
    <Panel title={`${quality.score}/100`}>
      <div className="row">
        {quality.hard_floors_passed ? (
          <span className="chip verified">Required checks passed</span>
        ) : (
          <span className="chip review">Needs work</span>
        )}
      </div>
      <div
        className="score-bar"
        role="img"
        aria-label={`Quality score ${quality.score} of 100`}
        data-score={String(quality.score)}
      />
      <p className="visually-hidden" aria-live="polite">
        {`Quality score ${quality.score} of 100`}
      </p>
      <div className="table-wrap" role="region" aria-label="Quality checks" tabIndex={0}>
        <table>
          <caption>Quality checks</caption>
          <thead>
            <tr>
              <th>Metric</th>
              <th>Score</th>
              <th>Minimum</th>
              <th>Requirement</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {quality.metrics.map((metric) => {
              const below = !metric.passed;
              return (
                <tr
                  key={metric.key}
                  data-metric={metric.key}
                  data-below={String(below)}
                  className={below ? "proof" : undefined}
                >
                  <th>{metric.key.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase())}</th>
                  <td>{metric.value.toFixed(2)}</td>
                  <td>{metric.floor.toFixed(2)}</td>
                  <td>{metric.hard ? "Required" : "Recommended"}</td>
                  <td>{below ? "Below minimum" : "Passed"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {quality.repair_hints.length > 0 ? (
        <ul>
          {quality.repair_hints.map((hint, idx) => (
            <li key={`${idx}-${hint}`}>{hint}</li>
          ))}
        </ul>
      ) : null}
    </Panel>
  );
}
