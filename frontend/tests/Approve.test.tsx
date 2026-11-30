import { test } from "node:test";
import assert from "node:assert/strict";
import type { RunAnswer } from "../src/contracts";
import { Approve } from "../src/screens/Approve";
import { cleanup, click, render } from "./setupDom";

const job = {
  company: "Acme",
  title: "Data Engineer",
  job_url: "https://example.com/job",
  score: 88,
  reasons: ["Strong evidence coverage", "One soft metric below floor"],
};

test("approve answers with an explicit boolean dict", () => {
  const answers: RunAnswer[] = [];
  const view = render(<Approve job={job} onAnswer={(value) => answers.push(value)} />);
  assert.match(view.container.textContent ?? "", /88\/100/);
  assert.match(view.container.textContent ?? "", /Strong evidence coverage/);
  click(view.container.querySelector("[data-action=approve]"));
  click(view.container.querySelector("[data-action=skip]"));
  assert.deepEqual(answers, [{ approved: true }, { approved: false }]);
  cleanup();
});

test("approve renders a hardened posting link and one heading", () => {
  const view = render(<Approve job={job} onAnswer={() => {}} />);
  const link = view.container.querySelector("a");
  assert.equal(link?.getAttribute("href"), "https://example.com/job");
  assert.equal(link?.getAttribute("rel"), "noopener noreferrer");
  assert.equal(view.container.querySelectorAll("h1").length, 1);
  cleanup();
});

test("approve omits unsafe posting links", () => {
  const view = render(<Approve job={{ ...job, job_url: "javascript:alert(1)" }} onAnswer={() => {}} />);
  assert.equal(view.container.querySelector("a"), null);
  cleanup();
});

test("approve surfaces an inline answer error", () => {
  const view = render(<Approve job={job} error="Answer rejected" onAnswer={() => {}} />);
  assert.match(view.container.querySelector("[role=alert]")?.textContent ?? "", /Answer rejected/);
  cleanup();
});
