import { test } from "node:test";
import assert from "node:assert/strict";
import { EMPTY_SNAPSHOT } from "../src/contracts";
import { screenKey } from "../src/screenKey";
import { snapshot } from "./fixtures";

test("setup wins over every run state", () => {
  assert.equal(screenKey("setup", EMPTY_SNAPSHOT), "setup");
  assert.equal(
    screenKey(
      "setup",
      snapshot({
        status: "running",
        pending: { interrupt_id: "i1", seq: 1, stage: "approve_review_job" },
      }),
    ),
    "setup",
  );
});

test("lost view and lost status both resolve to lost", () => {
  assert.equal(screenKey("lost", snapshot()), "lost");
  assert.equal(screenKey("searching", snapshot({ status: "lost" })), "lost");
});

test("done view, done status and cancelled status resolve to done", () => {
  assert.equal(screenKey("done", snapshot()), "done");
  assert.equal(screenKey("searching", snapshot({ status: "done" })), "done");
  assert.equal(screenKey("searching", snapshot({ status: "cancelled" })), "done");
});

test("failed status resolves to failed after setup, lost and done", () => {
  assert.equal(screenKey("searching", snapshot({ status: "failed" })), "failed");
  assert.equal(screenKey("setup", snapshot({ status: "failed" })), "setup");
});

test("queue view resolves before pending interrupts", () => {
  const pending = { interrupt_id: "i2", seq: 2, stage: "collect_single_field" as const };
  assert.equal(screenKey("queue", snapshot()), "queue");
  assert.equal(screenKey("queue", snapshot({ pending })), "queue");
});

test("workspace view resolves before pending interrupts", () => {
  const pending = { interrupt_id: "i3", seq: 3, stage: "review_submission" as const };
  assert.equal(screenKey("workspace", snapshot()), "workspace");
  assert.equal(screenKey("workspace", snapshot({ pending })), "workspace");
});

test("a pending interrupt carries its id in the screen key", () => {
  const view = screenKey(
    "searching",
    snapshot({ pending: { interrupt_id: "i7", seq: 4, stage: "review_submission" } }),
  );
  assert.equal(view, "interrupt:i7");
});

test("a retry pass resolves to retrying when no interrupt is pending", () => {
  assert.equal(screenKey("searching", snapshot({ retry_attempt: 1 })), "retrying");
  assert.equal(screenKey("searching", snapshot({ retry_attempt: 2 })), "retrying");
});

test("anything else falls through to searching", () => {
  assert.equal(screenKey("searching", snapshot()), "searching");
  assert.equal(screenKey("searching", EMPTY_SNAPSHOT), "searching");
});
