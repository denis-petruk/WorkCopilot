import { test } from "node:test";
import assert from "node:assert/strict";
import { EMPTY_SNAPSHOT } from "../src/contracts";
import { AppShell } from "../src/ui/AppShell";
import { Inspector } from "../src/ui/Inspector";
import { RunRail } from "../src/ui/RunRail";
import type { RunRailProps } from "../src/ui/RunRail";
import { snapshot } from "./fixtures";
import { cleanup, click, render } from "./setupDom";

function railProps(overrides: Partial<RunRailProps> = {}): RunRailProps {
  return {
    view: "searching",
    onView: () => {},
    onStop: () => {},
    cancelling: false,
    snapshot: snapshot(),
    ...overrides,
  };
}

test("RunRail keeps the four exact labels and marks only the active view", () => {
  const view = render(<RunRail {...railProps({ view: "queue" })} />);
  const nav = view.container.querySelector("nav[aria-label='Run views']");
  assert.ok(nav);
  const buttons = Array.from(nav.querySelectorAll("button"));
  assert.deepEqual(
    buttons.map((button) => button.textContent),
    ["Working", "Queue", "Workspace", "Stop current run"],
  );
  assert.equal(buttons[0]?.getAttribute("aria-current"), null);
  assert.equal(buttons[1]?.getAttribute("aria-current"), "page");
  assert.equal(buttons[2]?.getAttribute("aria-current"), null);
  assert.equal(nav.querySelectorAll("[aria-current=page]").length, 1);
  cleanup();
});

test("RunRail fires each navigation callback once", () => {
  const calls: string[] = [];
  const view = render(
    <RunRail
      {...railProps({
        onView: (next) => calls.push(next),
        onStop: () => calls.push("stop"),
      })}
    />,
  );
  const buttons = Array.from(view.container.querySelectorAll("button"));
  click(buttons[1]);
  click(buttons[2]);
  click(buttons[0]);
  click(view.container.querySelector("[data-action=stop-run]"));
  assert.deepEqual(calls, ["queue", "workspace", "searching", "stop"]);
  cleanup();
});

test("RunRail disables stop while a cancel is in flight", () => {
  const view = render(<RunRail {...railProps({ cancelling: true })} />);
  const stop = view.container.querySelector<HTMLButtonElement>("[data-action=stop-run]");
  assert.equal(stop?.disabled, true);
  assert.equal(stop?.textContent, "Stopping...");
  cleanup();
});

test("AppShell renders header copy, the status pill and only the supplied zones", () => {
  const view = render(
    <AppShell
      status="running"
      rail={<RunRail {...railProps()} />}
      inspector={null}
      children={<p>sheet body</p>}
    />,
  );
  const text = view.container.textContent ?? "";
  assert.match(text, /Job Agent/);
  assert.match(text, /Local workspace/);
  assert.match(text, /Running/);
  assert.match(text, /sheet body/);
  const body = view.container.querySelector(".app-body");
  assert.equal(body?.getAttribute("data-rail"), "true");
  assert.equal(body?.getAttribute("data-inspector"), "false");
  assert.notEqual(view.container.querySelector(".rail"), null);
  assert.equal(view.container.querySelector(".inspector"), null);
  cleanup();
});

test("Inspector renders nothing for an empty snapshot", () => {
  const view = render(<Inspector snapshot={EMPTY_SNAPSHOT} />);
  assert.equal((view.container.textContent ?? "").trim(), "");
  assert.equal(view.container.querySelector(".inspector-block"), null);
  assert.equal(view.container.querySelector(".meter"), null);
  cleanup();
});

test("Inspector omits quality and current job when the snapshot has none", () => {
  const view = render(<Inspector snapshot={snapshot({ quality: null, current: null })} />);
  const text = view.container.textContent ?? "";
  assert.doesNotMatch(text, /Quality/i);
  assert.doesNotMatch(text, /Current job/i);
  assert.match(text, /Run/);
  cleanup();
});

test("Inspector shows processed/quota text with an aria-hidden meter", () => {
  const view = render(<Inspector snapshot={snapshot({ processed_count: 1, quota: 5 })} />);
  assert.match(view.container.textContent ?? "", /1 \/ 5/);
  const meter = view.container.querySelector(".meter");
  assert.equal(meter?.getAttribute("aria-hidden"), "true");
  assert.notEqual(view.container.querySelector(".meter-fill"), null);
  cleanup();
});

test("Inspector surfaces lost events only when some were lost", () => {
  const quiet = render(<Inspector snapshot={snapshot({ lost_events: 0 })} />);
  assert.doesNotMatch(quiet.container.textContent ?? "", /not retained/);
  quiet.unmount();

  const lossy = render(<Inspector snapshot={snapshot({ lost_events: 4 })} />);
  assert.match(lossy.container.textContent ?? "", /4 events not retained/);
  cleanup();
});
