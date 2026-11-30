import { test } from "node:test";
import assert from "node:assert/strict";
import { EMPTY_SNAPSHOT, METRIC_KEYS, RUN_STATUSES, STAGES, type RunSnapshot } from "../src/contracts";

test("keeps the eight metrics in Python order", () => {
  assert.deepEqual([...METRIC_KEYS], [
    "truthfulness",
    "evidence_coverage",
    "metric_density",
    "jd_term_coverage",
    "term_discipline",
    "ats_text_ratio",
    "cliche_free",
    "section_completeness",
  ]);
});

test("keeps the four stages in graph order", () => {
  assert.deepEqual([...STAGES], [
    "configure_email_mcp",
    "approve_review_job",
    "collect_single_field",
    "review_submission",
  ]);
});

test("keeps run statuses", () => {
  assert.ok(RUN_STATUSES.includes("lost"));
  assert.equal(RUN_STATUSES.length, 7);
});

test("accepts a full snapshot and carries summaries plus error text", () => {
  const snapshot: RunSnapshot = {
    ...EMPTY_SNAPSHOT,
    run_id: "abc",
    status: "waiting",
    stage: "review_submission",
    queue_total: 3,
    processed_count: 1,
    pending: {
      interrupt_id: "i",
      seq: 4,
      stage: "review_submission",
      review_submission: {
        company: "Acme",
        title: "Engineer",
        job_url: "https://example.com/j",
        unanswered_fields: ["salary"],
        warnings: [],
        blocked: false,
        retry_exhausted: false,
        audit: { page_count: 1, passed: true },
        quality: null,
        artifacts: null,
      },
    },
    job_summaries: [
      {
        company: "Acme",
        title: "Engineer",
        fit_score: 80,
        decision: "queued",
        audit_passed: null,
        page_count: null,
        quality_score: null,
        warnings: [],
      },
    ],
    error_message: "",
  };
  assert.equal(snapshot.pending?.stage, "review_submission");
  assert.equal(snapshot.job_summaries.length, 1);
});
