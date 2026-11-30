import { test } from "node:test";
import assert from "node:assert/strict";
import { Queue } from "../src/screens/Queue";
import { Searching } from "../src/screens/Searching";
import { snapshot } from "./fixtures";
import { cleanup, click, render } from "./setupDom";

test("searching shows counts, usage, current job, aria-live=polite, and Cancel", () => {
  let cancelled = 0;
  const view = render(<Searching snapshot={snapshot()} onCancel={() => { cancelled += 1; }} />);
  assert.match(view.container.textContent ?? "", /1 of 5 processed/);
  assert.match(view.container.textContent ?? "", /Calls 3/);
  assert.match(view.container.textContent ?? "", /Prompt 120/);
  assert.match(view.container.textContent ?? "", /Completion 80/);
  assert.match(view.container.textContent ?? "", /Acme/);
  assert.notEqual(view.container.querySelector("[aria-live=polite]"), null);
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  click(view.container.querySelector("[data-action=cancel]"));
  assert.equal(cancelled, 1);
  cleanup();
});

test("searching shows and hides the retry pass text", () => {
  const plain = render(<Searching snapshot={snapshot()} onCancel={() => {}} />);
  assert.doesNotMatch(plain.container.textContent ?? "", /Pass 2 of 3/);
  plain.unmount();
  const retried = render(<Searching snapshot={snapshot({ retry_attempt: 2 })} onCancel={() => {}} />);
  assert.match(retried.container.textContent ?? "", /Pass 2 of 3/);
  cleanup();
});

test("searching surfaces an inline error without hiding the run", () => {
  const view = render(<Searching snapshot={snapshot()} error="Answer rejected" onCancel={() => {}} />);
  assert.match(view.container.querySelector("[role=alert]")?.textContent ?? "", /Answer rejected/);
  assert.match(view.container.textContent ?? "", /Working/);
  cleanup();
});

test("queue renders score rules, aria-live=polite, and text-plus-shape decision chips", () => {
  const rows = [
    ...snapshot().queue,
    { rank: 3, company: "Gamma", title: "ML Engineer", score: 68, decision: "skipped" as const },
  ];
  const view = render(<Queue rows={rows} onSelectJob={() => {}} />);
  assert.match(view.container.querySelector("[aria-live=polite]")?.textContent ?? "", /3 jobs ranked/);
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  assert.match(view.container.querySelector("[data-decision=applied]")?.className ?? "", /decision-applied/);
  assert.match(view.container.querySelector("[data-decision=queued]")?.className ?? "", /decision-queued/);
  assert.match(view.container.querySelector("[data-decision=skipped]")?.className ?? "", /decision-skipped/);
  assert.notEqual(view.container.querySelector("[data-score='91']"), null);
  cleanup();
});

test("queue opens the workspace with the clicked job rank", () => {
  const ranks: number[] = [];
  const view = render(<Queue rows={snapshot().queue} onSelectJob={(rank) => ranks.push(rank)} />);
  const buttons = view.container.querySelectorAll<HTMLButtonElement>("[data-action=select]");
  assert.equal(buttons[0]?.getAttribute("aria-label"), "Open workspace for Acme Data Engineer");
  click(buttons[0]);
  click(buttons[1]);
  assert.deepEqual(ranks, [1, 2]);
  cleanup();
});
