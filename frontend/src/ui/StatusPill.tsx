import type { QueueDecision } from "../contracts";
import type { StatusView } from "./statusTone";

export interface StatusPillProps extends StatusView {
  decision?: QueueDecision;
  className?: string;
}

/**
 * Text plus shape plus tone. The glyph is decorative for assistive technology;
 * the label is the meaning. A decision adds `data-decision` and `decision-<x>`
 * so the existing chip selectors keep working.
 */
export function StatusPill({ label, tone, glyph, decision, className }: StatusPillProps) {
  const classes = ["chip", "status-pill", decision ? `decision-${decision}` : "", className ?? ""]
    .filter((name) => name !== "")
    .join(" ");
  return (
    <span className={classes} data-tone={tone} {...(decision ? { "data-decision": decision } : {})}>
      <span className="glyph" aria-hidden="true">
        {glyph}
      </span>
      {label}
    </span>
  );
}
