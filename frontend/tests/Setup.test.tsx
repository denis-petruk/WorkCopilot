import { test } from "node:test";
import assert from "node:assert/strict";
import type { RunRequest } from "../src/contracts";
import { Setup } from "../src/screens/Setup";
import type { SetupProps } from "../src/screens/Setup";
import { preflight, resumes, snapshot } from "./fixtures";
import { cleanup, click, clickAsync, render, toggle, typeInto } from "./setupDom";

function props(overrides: Partial<SetupProps> = {}): SetupProps {
  return {
    preflight,
    resumes,
    error: "",
    starting: false,
    onStart: () => {},
    onRefresh: () => {},
    onCleanCache: async () => ({ cleaned: true, candidate_reset: false }),
    onResetCandidate: async () => ({ cleaned: true, candidate_reset: true }),
    ...overrides,
  };
}

test("renders filenames, sizes, dates, labeled radios, and no host path", () => {
  const view = render(<Setup {...props()} />);
  const text = view.container.textContent ?? "";
  assert.match(text, /alex-resume\.pdf/);
  assert.match(text, /2 KB/);
  assert.match(text, /2026-01-01/);
  assert.doesNotMatch(text, /\/Users\//);
  const radio = view.container.querySelector<HTMLInputElement>("input[type=radio]");
  assert.ok(radio);
  assert.equal(radio.getAttribute("aria-label"), "Select résumé alex-resume.pdf");
  const label = view.container.querySelector(`label[for="${radio.id}"]`);
  assert.ok(label);
  assert.match(label.className, /radio-target/);
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  cleanup();
});

test("shows the synthetic test lane chip only when preflight says so", () => {
  const lane = render(<Setup {...props()} />);
  assert.match(lane.container.textContent ?? "", /Synthetic test lane/);
  lane.unmount();
  const plain = render(<Setup {...props({ preflight: { ...preflight, test_lane: false } })} />);
  assert.doesNotMatch(plain.container.textContent ?? "", /Synthetic test lane/);
  cleanup();
});

test("disables Start when preflight fails and offers labeled Retry buttons", () => {
  let refreshed = 0;
  const view = render(
    <Setup
      {...props({
        preflight: { ...preflight, ollama: false, playwright: false },
        onRefresh: () => {
          refreshed += 1;
        },
      })}
    />,
  );
  const start = view.container.querySelector<HTMLButtonElement>("[data-action=start]");
  assert.equal(start?.disabled, true);
  assert.match(view.container.textContent ?? "", /Ollama/);
  assert.match(view.container.textContent ?? "", /Playwright/);
  const retries = view.container.querySelectorAll<HTMLButtonElement>("[data-action=refresh]");
  assert.equal(retries.length, 2);
  assert.equal(retries[0]?.getAttribute("aria-label"), "Retry Ollama check");
  assert.equal(retries[1]?.getAttribute("aria-label"), "Retry Playwright check");
  click(retries[0]);
  assert.equal(refreshed, 1);
  cleanup();
});

test("sends a RunRequest built from every labeled form control", () => {
  const requests: RunRequest[] = [];
  const view = render(<Setup {...props({ onStart: (request) => requests.push(request) })} />);
  for (const id of ["f-query", "f-results_wanted", "f-quota", "f-auto_fill", "f-new_user"]) {
    assert.notEqual(view.container.querySelector(`label[for="${id}"]`), null);
  }
  typeInto(view.container.querySelector<HTMLInputElement>("#f-query"), "data engineer");
  typeInto(view.container.querySelector<HTMLInputElement>("#f-results_wanted"), "12");
  typeInto(view.container.querySelector<HTMLInputElement>("#f-quota"), "3");
  toggle(view.container.querySelector<HTMLInputElement>("#f-auto_fill"), false);
  toggle(view.container.querySelector<HTMLInputElement>("#f-new_user"), true);
  click(view.container.querySelector("[data-action=start]"));
  assert.deepEqual(requests, [
    {
      resume_id: "0123456789abcdef",
      query: "data engineer",
      results_wanted: 12,
      quota: 3,
      auto_fill: false,
      new_user: true,
    },
  ]);
  cleanup();
});

test("guards against double-start and disables Start without a résumé", () => {
  let starts = 0;
  const starting = render(<Setup {...props({ starting: true, onStart: () => { starts += 1; } })} />);
  const startBtn = starting.container.querySelector<HTMLButtonElement>("[data-action=start]");
  assert.equal(startBtn?.disabled, true);
  assert.match(starting.container.textContent ?? "", /Starting\.\.\./);
  click(startBtn);
  assert.equal(starts, 0);
  starting.unmount();

  const empty = render(<Setup {...props({ resumes: [] })} />);
  assert.equal(empty.container.querySelector<HTMLButtonElement>("[data-action=start]")?.disabled, true);
  assert.match(empty.container.textContent ?? "", /No résumés found/);
  cleanup();
});

test("cleans the cache and surfaces maintenance errors as role=alert", async () => {
  let cleaned = 0;
  const view = render(
    <Setup
      {...props({
        onCleanCache: async () => {
          cleaned += 1;
          return { cleaned: true, candidate_reset: false };
        },
      })}
    />,
  );
  await clickAsync(view.container.querySelector("[data-action=clean-cache]"));
  assert.equal(cleaned, 1);
  assert.match(view.container.querySelector("[role=status]")?.textContent ?? "", /Cache cleaned/);
  view.unmount();

  const failing = render(
    <Setup
      {...props({
        onCleanCache: async () => {
          throw new Error("A run is active");
        },
      })}
    />,
  );
  await clickAsync(failing.container.querySelector("[data-action=clean-cache]"));
  assert.match(failing.container.querySelector("[role=alert]")?.textContent ?? "", /A run is active/);
  cleanup();
});

test("requires two-step inline confirmation before resetting the candidate and allows cancelling", async () => {
  let resets = 0;
  const view = render(
    <Setup
      {...props({
        onResetCandidate: async () => {
          resets += 1;
          return { cleaned: true, candidate_reset: true };
        },
      })}
    />,
  );
  click(view.container.querySelector("[data-action=reset-candidate]"));
  assert.equal(resets, 0);
  assert.notEqual(view.container.querySelector("[data-confirm-reset=true]"), null);
  click(view.container.querySelector("[data-action=cancel-reset-candidate]"));
  assert.equal(view.container.querySelector("[data-confirm-reset=true]"), null);
  assert.equal(resets, 0);

  click(view.container.querySelector("[data-action=reset-candidate]"));
  await clickAsync(view.container.querySelector("[data-action=confirm-reset-candidate]"));
  assert.equal(resets, 1);
  assert.match(view.container.querySelector("[role=status]")?.textContent ?? "", /Candidate profile reset/);
  cleanup();
});

test("surfaces a run start failure as a role=alert banner", () => {
  const view = render(<Setup {...props({ error: "A run is already active" })} />);
  const alert = view.container.querySelector("[role=alert]");
  assert.match(alert?.textContent ?? "", /A run is already active/);
  cleanup();
});

test("keeps the fixture snapshot available for other screens", () => {
  assert.equal(snapshot().run_id, "run1");
});
