import type { RunSnapshot } from "../contracts";
import type { View } from "../screenKey";

export interface RunRailProps {
  view: View;
  onView(next: "searching" | "queue" | "workspace"): void;
  onStop(): void;
  cancelling: boolean;
  snapshot: RunSnapshot;
}

/**
 * `nav[aria-label="Run views"]` keeps its four text nodes verbatim. The active
 * marker is purely CSS (`::before`/border), never a glyph inside the label.
 */
export function RunRail({ view, onView, onStop, cancelling, snapshot }: RunRailProps) {
  return (
    <nav className="rail" aria-label="Run views" data-status={snapshot.status}>
      <button
        type="button"
        aria-current={view === "searching" ? "page" : undefined}
        onClick={() => onView("searching")}
      >
        Working
      </button>
      <button
        type="button"
        aria-current={view === "queue" ? "page" : undefined}
        onClick={() => onView("queue")}
      >
        Queue
      </button>
      <button
        type="button"
        aria-current={view === "workspace" ? "page" : undefined}
        onClick={() => onView("workspace")}
      >
        Workspace
      </button>
      <button
        type="button"
        className="stop-run"
        data-action="stop-run"
        disabled={cancelling}
        onClick={onStop}
      >
        {cancelling ? "Stopping..." : "Stop current run"}
      </button>
    </nav>
  );
}
