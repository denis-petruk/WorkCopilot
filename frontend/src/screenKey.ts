import type { RunSnapshot } from "./contracts";

export type View = "setup" | "searching" | "queue" | "workspace" | "done" | "lost";

export type ScreenKey = View | "failed" | "retrying" | `interrupt:${string}`;

/**
 * Derive the screen key from the view and the live snapshot.
 *
 * The order is deliberate and mirrors the previous inline expression in
 * `App.tsx`: setup, then lost, then done/cancelled, then failed, then the
 * explicit queue and workspace views, then a pending interrupt, then a retry
 * pass, and finally the working screen.
 */
export function screenKey(view: View, snapshot: RunSnapshot): ScreenKey {
  if (view === "setup") return "setup";
  if (view === "lost" || snapshot.status === "lost") return "lost";
  if (view === "done" || snapshot.status === "done" || snapshot.status === "cancelled") return "done";
  if (snapshot.status === "failed") return "failed";
  if (view === "queue") return "queue";
  if (view === "workspace") return "workspace";
  if (snapshot.pending) return `interrupt:${snapshot.pending.interrupt_id}`;
  if (snapshot.retry_attempt > 0) return "retrying";
  return "searching";
}
