import type { QueueDecision, RunStatus } from "../contracts";

export type Tone = "neutral" | "active" | "waiting" | "verified" | "review" | "danger";

export interface StatusView {
  label: string;
  tone: Tone;
  glyph: string;
}

/**
 * Status always carries a label, a tone and a block glyph, so shape and text
 * never depend on colour alone.
 */
export function runStatusView(status: RunStatus): StatusView {
  switch (status) {
    case "idle":
      return { label: "Idle", tone: "neutral", glyph: "◇" };
    case "running":
      return { label: "Running", tone: "active", glyph: "●" };
    case "waiting":
      return { label: "Waiting for you", tone: "waiting", glyph: "◇" };
    case "done":
      return { label: "Done", tone: "verified", glyph: "●" };
    case "failed":
      return { label: "Failed", tone: "danger", glyph: "▲" };
    case "cancelled":
      return { label: "Cancelled", tone: "neutral", glyph: "×" };
    case "lost":
      return { label: "Lost", tone: "danger", glyph: "▲" };
    default:
      return { label: "Idle", tone: "neutral", glyph: "◇" };
  }
}

export function decisionView(decision: QueueDecision): StatusView {
  switch (decision) {
    case "queued":
      return { label: "Queued", tone: "neutral", glyph: "◇" };
    case "applied":
      return { label: "Applied", tone: "verified", glyph: "●" };
    case "skipped":
      return { label: "Skipped", tone: "review", glyph: "×" };
    default:
      return { label: "Queued", tone: "neutral", glyph: "◇" };
  }
}
