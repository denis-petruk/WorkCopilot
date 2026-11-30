import { test } from "node:test";
import assert from "node:assert/strict";
import { LOG_LIMIT, appendLog } from "../src/screens/LogsPanel";
import { TABS, Workspace } from "../src/screens/Workspace";
import { bundle, quality, snapshot } from "./fixtures";
import { cleanup, click, press, render } from "./setupDom";

test("renders five tabs with the résumé first", () => {
  const view = render(
    <Workspace runId="run1" bundle={bundle} quality={quality} snapshot={snapshot()} logs={["one"]} onBack={() => {}} />,
  );
  const tabs = view.container.querySelectorAll("[role=tab]");
  assert.deepEqual(
    Array.from(tabs).map((tab) => tab.textContent),
    [...TABS],
  );
  assert.equal(tabs[0]?.getAttribute("aria-selected"), "true");
  assert.equal(tabs[0]?.getAttribute("aria-current"), "step");
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  cleanup();
});

test("keeps the letter tab present without a cover letter and handles null quality", () => {
  const view = render(
    <Workspace runId="run1" bundle={bundle} quality={null} snapshot={snapshot()} logs={[]} onBack={() => {}} />,
  );
  const panels = Array.from(view.container.querySelectorAll("[role=tabpanel]"));
  const letter = panels.find((panel) => (panel.textContent ?? "").includes("No cover letter"));
  assert.match(letter?.textContent ?? "", /No cover letter for this job/);
  assert.match(view.container.textContent ?? "", /No quality report for this job/);
  cleanup();
});

test("renders eight quality rows in canonical order with hard/soft tags", () => {
  const view = render(
    <Workspace runId="run1" bundle={bundle} quality={quality} snapshot={snapshot()} logs={[]} onBack={() => {}} />,
  );
  const rows = view.container.querySelectorAll("tr[data-metric]");
  assert.deepEqual(
    Array.from(rows).map((row) => row.getAttribute("data-metric")),
    quality.metrics.map((metric) => metric.key),
  );
  assert.match(view.container.textContent ?? "", /82\/100/);
  assert.match(view.container.textContent ?? "", /Needs work/);
  assert.match(view.container.textContent ?? "", /Required/);
  assert.match(view.container.textContent ?? "", /Below minimum/);
  assert.equal(view.container.querySelectorAll("[aria-live=polite]").length, 1);
  cleanup();
});

test("shows the blocked form banner naming the blocker with role=alert", () => {
  const blocked = snapshot({
    retry_exhausted: true,
    pending: {
      interrupt_id: "i",
      seq: 4,
      stage: "review_submission",
      review_submission: {
        company: "Acme",
        title: "Data Engineer",
        job_url: "https://example.com/job",
        unanswered_fields: ["Desired salary"],
        warnings: [],
        blocked: true,
        retry_exhausted: true,
        audit: null,
        quality,
        artifacts: bundle,
      },
    },
  });
  const view = render(
    <Workspace runId="run1" bundle={bundle} quality={quality} snapshot={blocked} logs={[]} onBack={() => {}} />,
  );
  const alerts = Array.from(view.container.querySelectorAll("[role=alert]")).map((el) => el.textContent ?? "");
  assert.ok(alerts.some((text) => /Retry limit reached/.test(text)));
  assert.ok(alerts.some((text) => /Desired salary blocks this form/.test(text)));
  cleanup();
});

test("caps logs at 2,000 lines with aria-live=off and navigates tabs via ArrowLeft/ArrowRight/Home/End", () => {
  let lines: string[] = [];
  for (let index = 0; index < LOG_LIMIT + 5; index += 1) lines = appendLog(lines, `line ${index}`);
  assert.equal(lines.length, LOG_LIMIT);
  assert.equal(lines[0], "line 5");
  assert.equal(lines.at(-1), `line ${LOG_LIMIT + 4}`);

  const view = render(
    <Workspace runId="run1" bundle={bundle} quality={quality} snapshot={snapshot()} logs={lines} onBack={() => {}} />,
  );
  const pre = view.container.querySelector("pre");
  assert.equal(pre?.getAttribute("aria-live"), "off");

  const tabs = view.container.querySelectorAll<HTMLButtonElement>("[role=tab]");
  const first = tabs[0];
  const second = tabs[1];
  const last = tabs[tabs.length - 1];
  assert.ok(first && second && last);
  first.focus();
  press(first, "ArrowRight");
  assert.equal(document.activeElement, second);
  assert.equal(second.getAttribute("aria-selected"), "true");
  press(second, "End");
  assert.equal(document.activeElement, last);
  assert.equal(last.getAttribute("aria-selected"), "true");
  press(last, "Home");
  assert.equal(document.activeElement, first);
  assert.equal(first.getAttribute("aria-selected"), "true");
  press(first, "ArrowLeft");
  assert.equal(document.activeElement, last);
  assert.equal(last.getAttribute("aria-selected"), "true");
  cleanup();
});

test("back button leaves the workspace", () => {
  let backs = 0;
  const view = render(
    <Workspace
      runId="run1"
      bundle={bundle}
      quality={quality}
      snapshot={snapshot()}
      logs={[]}
      onBack={() => {
        backs += 1;
      }}
    />,
  );
  click(view.container.querySelector("[data-action=back]"));
  assert.equal(backs, 1);
  cleanup();
});
