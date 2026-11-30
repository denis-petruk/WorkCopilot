import { useRef, useState, type KeyboardEvent } from "react";
import { artifactUrl } from "../api/client";
import type { Bundle, QualityView, RunSnapshot } from "../contracts";
import { Panel } from "../ui/Panel";
import { ScreenFrame } from "../ui/ScreenFrame";
import { LogsPanel } from "./LogsPanel";
import { QualityPanel } from "./QualityPanel";

export const TABS = ["Résumé", "Letter", "Quality", "Form", "Logs"] as const;
export type TabName = (typeof TABS)[number];

export interface WorkspaceProps {
  runId: string;
  bundle: Bundle | null;
  quality: QualityView | null;
  snapshot: RunSnapshot;
  logs: readonly string[];
  onBack?: () => void;
}

export function Workspace({ runId, bundle, quality, snapshot, logs, onBack }: WorkspaceProps) {
  const [selected, setSelected] = useState<TabName>("Résumé");
  const tabRefs = useRef<Partial<Record<TabName, HTMLButtonElement | null>>>({});

  const submission = snapshot.pending?.review_submission ?? null;

  function focusTab(name: TabName) {
    setSelected(name);
    tabRefs.current[name]?.focus();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>, current: TabName) {
    const index = TABS.indexOf(current);
    if (event.key === "ArrowRight") {
      event.preventDefault();
      focusTab(TABS[(index + 1) % TABS.length] ?? "Résumé");
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      focusTab(TABS[(index - 1 + TABS.length) % TABS.length] ?? "Résumé");
    } else if (event.key === "Home") {
      event.preventDefault();
      focusTab(TABS[0]);
    } else if (event.key === "End") {
      event.preventDefault();
      focusTab(TABS[TABS.length - 1] ?? "Logs");
    }
  }

  function renderPdf(label: string, ref: { artifact_id: string } | null | undefined) {
    if (!ref) {
      return <p className="muted">{`No ${label.toLowerCase()} for this job`}</p>;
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
      coordinate="05 / WORKSPACE"
      title="Job workspace"
      actions={
        onBack ? (
          <button type="button" data-action="back" onClick={onBack}>
            Back
          </button>
        ) : null
      }
    >
      <div role="tablist" className="tablist" aria-label="Workspace sections">
        {TABS.map((name) => {
          const active = name === selected;
          const id = `tab-${name.toLowerCase()}`;
          return (
            <button
              key={name}
              ref={(node) => {
                tabRefs.current[name] = node;
              }}
              type="button"
              role="tab"
              id={id}
              aria-selected={active}
              aria-current={active ? "step" : undefined}
              aria-controls={`panel-${name.toLowerCase()}`}
              tabIndex={active ? 0 : -1}
              onClick={() => setSelected(name)}
              onKeyDown={(event) => handleKeyDown(event, name)}
            >
              {name}
            </button>
          );
        })}
      </div>

      <section
        id="panel-résumé"
        role="tabpanel"
        aria-labelledby="tab-résumé"
        className="stack"
        hidden={selected !== "Résumé"}
      >
        {renderPdf("Résumé", bundle?.resume)}
      </section>

      <section
        id="panel-letter"
        role="tabpanel"
        aria-labelledby="tab-letter"
        className="stack"
        hidden={selected !== "Letter"}
      >
        {bundle?.cover_letter ? (
          renderPdf("Cover letter", bundle.cover_letter)
        ) : (
          <p className="muted">No cover letter for this job</p>
        )}
      </section>

      <section
        id="panel-quality"
        role="tabpanel"
        aria-labelledby="tab-quality"
        className="stack"
        hidden={selected !== "Quality"}
      >
        <QualityPanel quality={quality} />
      </section>

      <section
        id="panel-form"
        role="tabpanel"
        aria-labelledby="tab-form"
        className="stack"
        hidden={selected !== "Form"}
      >
        <Panel title="Form" note={`Fill attempt ${snapshot.retry_attempt + 1} of 3`}>
          {snapshot.retry_exhausted ? (
            <p role="alert" className="banner">
              Retry limit reached
            </p>
          ) : null}
          <p>
            {`${snapshot.processed_count} filled · ${Math.max(0, snapshot.queue_total - snapshot.processed_count)} remaining`}
          </p>
          {submission?.blocked ? (
            <p role="alert" className="banner">
              {`${submission.unanswered_fields[0] ?? "A required question"} blocks this form. Finish it in the browser.`}
            </p>
          ) : null}
        </Panel>
      </section>

      <section
        id="panel-logs"
        role="tabpanel"
        aria-labelledby="tab-logs"
        className="stack"
        hidden={selected !== "Logs"}
      >
        <LogsPanel lines={logs} />
      </section>
    </ScreenFrame>
  );
}
