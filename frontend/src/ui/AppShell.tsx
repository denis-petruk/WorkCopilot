import type { ReactNode } from "react";
import type { RunStatus } from "../contracts";
import { runStatusView } from "./statusTone";
import { StatusPill } from "./StatusPill";

export interface AppShellProps {
  status: RunStatus;
  rail: ReactNode | null;
  inspector: ReactNode | null;
  children: ReactNode;
}

/**
 * Header = run status, rail = navigation, sheet = the current screen,
 * inspector = run facts. Zones that have no content are not rendered at all,
 * so the grid never reserves an empty column.
 */
export function AppShell({ status, rail, inspector, children }: AppShellProps) {
  return (
    <div className="shell">
      <header className="shell-header">
        <div className="shell-status">
          <span className="app-brand">Job Agent</span>
          <span className="app-context">Local workspace</span>
        </div>
        <StatusPill {...runStatusView(status)} />
      </header>
      <div
        className="app-body"
        data-rail={rail ? "true" : "false"}
        data-inspector={inspector ? "true" : "false"}
      >
        {rail}
        <div className="screen-slot">{children}</div>
        {inspector}
      </div>
    </div>
  );
}
