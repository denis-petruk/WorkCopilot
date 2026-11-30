import { test } from "node:test";
import assert from "node:assert/strict";
import { Panel } from "../src/ui/Panel";
import { ScreenFrame } from "../src/ui/ScreenFrame";
import { StatusPill } from "../src/ui/StatusPill";
import { decisionView } from "../src/ui/statusTone";
import { cleanup, render } from "./setupDom";

test("ScreenFrame renders exactly one h1 with its coordinate and meta", () => {
  const view = render(
    <ScreenFrame coordinate="02 / WORKING" title="Working" meta="1 of 5 processed">
      <p>Body</p>
    </ScreenFrame>,
  );
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  assert.equal(view.container.querySelector("h1")?.textContent, "Working");
  assert.match(view.container.textContent ?? "", /02 \/ WORKING/);
  assert.match(view.container.textContent ?? "", /1 of 5 processed/);
  assert.equal(view.container.textContent?.includes("Body"), true);
  cleanup();
});

test("ScreenFrame omits the meta and actions regions when they are absent", () => {
  const view = render(
    <ScreenFrame coordinate="11 / LOST" title="Run lost">
      <p>Body</p>
    </ScreenFrame>,
  );
  assert.equal(view.container.querySelector(".screen-meta"), null);
  assert.equal(view.container.querySelector(".screen-actions"), null);
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  cleanup();
});

test("ScreenFrame keeps right-aligned actions in the frame head", () => {
  const view = render(
    <ScreenFrame
      coordinate="04 / QUEUE"
      title="Ranked jobs"
      actions={<button type="button">Open</button>}
    >
      <p>Body</p>
    </ScreenFrame>,
  );
  assert.equal(view.container.querySelectorAll(".screen-head button").length, 1);
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  cleanup();
});

test("Panel renders one block h2 with its optional note", () => {
  const view = render(
    <Panel title="Unanswered" note="2 fields">
      <ul>
        <li>Desired salary</li>
      </ul>
    </Panel>,
  );
  assert.equal(view.container.querySelectorAll("h2").length, 1);
  assert.equal(view.container.querySelector("h2")?.textContent, "Unanswered");
  assert.match(view.container.textContent ?? "", /2 fields/);
  assert.equal(view.container.querySelectorAll("h1").length, 0);
  cleanup();
});

test("Panel omits the note when it is not supplied", () => {
  const view = render(
    <Panel title="Warnings">
      <p>None</p>
    </Panel>,
  );
  assert.equal(view.container.querySelector(".panel-note"), null);
  assert.equal(view.container.querySelectorAll("h2").length, 1);
  cleanup();
});

test("StatusPill sets data-decision, the decision class and an aria-hidden glyph", () => {
  const view = render(<StatusPill {...decisionView("applied")} decision="applied" />);
  const pill = view.container.querySelector("[data-decision=applied]");
  assert.ok(pill);
  assert.match(pill.className, /status-pill/);
  assert.match(pill.className, /decision-applied/);
  assert.equal(pill.getAttribute("data-tone"), "verified");
  assert.equal(pill.querySelector(".glyph")?.getAttribute("aria-hidden"), "true");
  assert.match(pill.textContent ?? "", /Applied/);
  cleanup();
});

test("StatusPill without a decision keeps the plain status shape", () => {
  const view = render(<StatusPill label="Waiting for you" tone="waiting" glyph="◇" />);
  const pill = view.container.querySelector(".status-pill");
  assert.ok(pill);
  assert.equal(pill.hasAttribute("data-decision"), false);
  assert.equal(pill.getAttribute("data-tone"), "waiting");
  assert.match(pill.textContent ?? "", /Waiting for you/);
  cleanup();
});
