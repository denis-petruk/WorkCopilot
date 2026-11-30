import { test } from "node:test";
import assert from "node:assert/strict";
import { RUN_STATUSES, type QueueDecision, type RunStatus } from "../src/contracts";
import { decisionView, runStatusView } from "../src/ui/statusTone";

const LABELS: Record<RunStatus, string> = {
  idle: "Idle",
  running: "Running",
  waiting: "Waiting for you",
  done: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
  lost: "Lost",
};

const TONES: Record<RunStatus, string> = {
  idle: "neutral",
  running: "active",
  waiting: "waiting",
  done: "verified",
  failed: "danger",
  cancelled: "neutral",
  lost: "danger",
};

test("every run status keeps its exact label", () => {
  for (const status of RUN_STATUSES) {
    assert.equal(runStatusView(status).label, LABELS[status]);
  }
});

test("every run status maps to its semantic tone", () => {
  for (const status of RUN_STATUSES) {
    assert.equal(runStatusView(status).tone, TONES[status]);
  }
});

test("every run status carries a non-empty block glyph", () => {
  for (const status of RUN_STATUSES) {
    assert.ok(runStatusView(status).glyph.length > 0);
  }
});

test("decisions keep their labels, tones and glyphs", () => {
  const expected: Array<[QueueDecision, string, string, string]> = [
    ["queued", "Queued", "neutral", "◇"],
    ["applied", "Applied", "verified", "●"],
    ["skipped", "Skipped", "review", "×"],
  ];
  for (const [decision, label, tone, glyph] of expected) {
    assert.deepEqual(decisionView(decision), { label, tone, glyph });
  }
});

test("status shape never depends on colour alone", () => {
  const glyphs = new Set([
    ...RUN_STATUSES.map((status) => runStatusView(status).glyph),
    ...(["queued", "applied", "skipped"] as QueueDecision[]).map((decision) => decisionView(decision).glyph),
  ]);
  assert.deepEqual([...glyphs].sort(), ["●", "◇", "▲", "×"].sort());
});
