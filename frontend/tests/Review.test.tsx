import { test } from "node:test";
import assert from "node:assert/strict";
import type { RunAnswer } from "../src/contracts";
import { Done, LostScreen } from "../src/screens/Done";
import { Question } from "../src/screens/Question";
import { Retrying } from "../src/screens/Retrying";
import { Review } from "../src/screens/Review";
import { prompt, quality, snapshot, submission } from "./fixtures";
import { cleanup, click, render, toggle, typeInto } from "./setupDom";

test("review gates Mark submitted on the acknowledgement checkbox", () => {
  const answers: RunAnswer[] = [];
  const view = render(<Review runId="run1" submission={submission} onAnswer={(value) => answers.push(value)} />);
  assert.equal(view.container.querySelector<HTMLButtonElement>("[data-action=applied]")?.disabled, true);
  assert.notEqual(view.container.querySelector('label[for="ack-submit"]'), null);
  toggle(view.container.querySelector<HTMLInputElement>("#ack-submit"), true);
  assert.equal(view.container.querySelector<HTMLButtonElement>("[data-action=applied]")?.disabled, false);
  click(view.container.querySelector("[data-action=applied]"));
  assert.deepEqual(answers, [{ outcome: "applied", acknowledged_manual_submit: true }]);
  cleanup();
});

test("review labels #skip-reason and sends skipped with a reason and retry when available", () => {
  const answers: RunAnswer[] = [];
  const view = render(
    <Review
      runId="run1"
      submission={{ ...submission, retry_exhausted: false }}
      onAnswer={(value) => answers.push(value)}
    />,
  );
  assert.notEqual(view.container.querySelector('label[for="skip-reason"]'), null);
  typeInto(view.container.querySelector<HTMLInputElement>("#skip-reason"), "salary mismatch");
  click(view.container.querySelector("[data-action=skipped]"));
  assert.deepEqual(answers[0], { outcome: "skipped", reason: "salary mismatch" });
  click(view.container.querySelector("[data-action=retry]"));
  assert.equal(answers[1], "retry");
  cleanup();
});

test("review explains blocked and exhausted states with role=alert", () => {
  const view = render(<Review runId="run1" submission={submission} onAnswer={() => {}} />);
  const alerts = Array.from(view.container.querySelectorAll("[role=alert]")).map((el) => el.textContent ?? "");
  assert.ok(alerts.some((text) => /Desired salary blocked the form/.test(text)));
  assert.ok(alerts.some((text) => /Retry limit reached/.test(text)));
  assert.equal(view.container.querySelector<HTMLButtonElement>("[data-action=retry]")?.disabled, true);
  cleanup();
});

test("review contains no submit control and hardens external links", () => {
  const view = render(<Review runId="run1" submission={submission} onAnswer={() => {}} />);
  for (const button of view.container.querySelectorAll("button")) {
    assert.notEqual(button.textContent?.trim().toLowerCase(), "submit");
    assert.equal(button.getAttribute("type"), "button");
  }
  const link = view.container.querySelector("a");
  assert.equal(link?.getAttribute("rel"), "noopener noreferrer");
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  cleanup();
});

test("question makes hard PII read-only and skippable", () => {
  const answers: RunAnswer[] = [];
  const view = render(<Question prompt={prompt} onAnswer={(value) => answers.push(value)} />);
  assert.match(view.container.textContent ?? "", /1 of 3/);
  assert.notEqual(view.container.querySelector('label[for="question-input"]'), null);
  assert.equal(view.container.querySelector<HTMLInputElement>("#question-input")?.readOnly, true);
  assert.equal(view.container.querySelector<HTMLButtonElement>("[data-action=submit]")?.disabled, true);
  click(view.container.querySelector("[data-action=skip]"));
  assert.deepEqual(answers, ["skip"]);
  cleanup();
});

test("question renders select, number, and email branches with real prompt counters", () => {
  const answers: RunAnswer[] = [];
  const selectView = render(
    <Question
      prompt={{
        ...prompt,
        key: "work_auth_ca",
        label: "Authorized to work in Canada?",
        field_type: "select",
        options: ["Yes", "No"],
        prompt_index: 1,
        prompt_total: 3,
      }}
      onAnswer={(value) => answers.push(value)}
    />,
  );
  assert.match(selectView.container.textContent ?? "", /1 of 3/);
  const selectEl = selectView.container.querySelector<HTMLSelectElement>("select#question-input");
  assert.ok(selectEl);
  typeInto(selectEl, "Yes");
  click(selectView.container.querySelector("[data-action=submit]"));
  selectView.unmount();

  const numberView = render(
    <Question
      prompt={{
        ...prompt,
        key: "years_experience",
        label: "Years of experience",
        field_type: "number",
        options: [],
        prompt_index: 2,
        prompt_total: 3,
      }}
      onAnswer={(value) => answers.push(value)}
    />,
  );
  assert.match(numberView.container.textContent ?? "", /2 of 3/);
  const numInput = numberView.container.querySelector<HTMLInputElement>("#question-input");
  assert.equal(numInput?.type, "number");
  typeInto(numInput, "6");
  click(numberView.container.querySelector("[data-action=submit]"));
  numberView.unmount();

  const emailView = render(
    <Question
      prompt={{
        ...prompt,
        key: "contact_email",
        label: "Contact email",
        field_type: "email",
        options: [],
        prompt_index: 3,
        prompt_total: 3,
      }}
      onAnswer={(value) => answers.push(value)}
    />,
  );
  assert.match(emailView.container.textContent ?? "", /3 of 3/);
  const emailInput = emailView.container.querySelector<HTMLInputElement>("#question-input");
  assert.equal(emailInput?.type, "email");
  typeInto(emailInput, "alex@example.com");
  click(emailView.container.querySelector("[data-action=submit]"));

  assert.deepEqual(answers, [{ value: "Yes" }, { value: "6" }, { value: "alex@example.com" }]);
  cleanup();
});

test("retrying shows aria-live=polite, the pass count, walls note, and cancel", () => {
  let cancelled = 0;
  const view = render(<Retrying snapshot={snapshot({ retry_attempt: 2 })} onCancel={() => { cancelled += 1; }} />);
  assert.match(view.container.querySelector("[aria-live=polite]")?.textContent ?? "", /Pass 2 of 3/);
  assert.match(view.container.textContent ?? "", /walls/);
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  click(view.container.querySelector("[data-action=cancel]"));
  assert.equal(cancelled, 1);
  cleanup();
});

test("done shows counts, cancelled copy, mean quality, usage, summary table and restart", () => {
  let restarted = 0;
  const view = render(
    <Done snapshot={snapshot({ quality, status: "done" })} outcome="applied" onStartAnother={() => { restarted += 1; }} />,
  );
  assert.match(view.container.textContent ?? "", /1 applied · 1 skipped · 2 ranked/);
  assert.match(view.container.textContent ?? "", /Mean quality 82\/100/);
  assert.match(view.container.textContent ?? "", /Usage: 3 calls/);
  assert.notEqual(view.container.querySelector("[data-summary-table=true]"), null);
  assert.match(view.container.textContent ?? "", /salary unknown/);
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  click(view.container.querySelector("[data-action=another]"));
  assert.equal(restarted, 1);
  view.unmount();

  const cancelled = render(
    <Done snapshot={snapshot({ quality, status: "cancelled" })} outcome="skipped" onStartAnother={() => {}} />,
  );
  assert.match(cancelled.container.textContent ?? "", /Run cancelled\./);
  cleanup();
});

test("lost card names the run and offers a fresh run", () => {
  let restarted = 0;
  const view = render(<LostScreen runId="run9" onStartAnother={() => { restarted += 1; }} />);
  assert.match(view.container.textContent ?? "", /Run lost/);
  assert.match(view.container.textContent ?? "", /run9/);
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  click(view.container.querySelector("[data-action=another]"));
  assert.equal(restarted, 1);
  cleanup();
});
