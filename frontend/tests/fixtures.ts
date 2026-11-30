import type {
  Bundle,
  FieldPromptView,
  MetricKey,
  Preflight,
  QualityView,
  ResumeSummary,
  RunJobSummary,
  RunSnapshot,
  SubmissionView,
} from "../src/contracts";
import { METRIC_KEYS } from "../src/contracts";

export const quality: QualityView = {
  score: 82,
  hard_floors_passed: false,
  metrics: METRIC_KEYS.map((key: MetricKey, index) => ({
    key,
    value: 0.95 - index * 0.1,
    floor: 0.9,
    passed: index !== 2,
    hard: index < 3,
  })),
  repair_hints: ["metric_density: 0.75 < 0.90 (soft)"],
};

export const bundle: Bundle = {
  resume: { artifact_id: "r".repeat(22), filename: "resume.pdf", kind: "resume" },
  cover_letter: null,
};

export const preflight: Preflight = {
  ollama: true,
  ollama_detail: "ready",
  playwright: true,
  models: {},
  num_ctx: 8192,
  test_lane: true,
};

export const resumes: ResumeSummary[] = [
  { resume_id: "0123456789abcdef", filename: "alex-resume.pdf", size_bytes: 2048, modified_at: "2026-01-01T00:00:00Z" },
];

export const jobSummaries: RunJobSummary[] = [
  {
    company: "Acme",
    title: "Data Engineer",
    fit_score: 91,
    decision: "applied",
    audit_passed: true,
    page_count: 1,
    quality_score: 82,
    warnings: [],
  },
  {
    company: "Beta",
    title: "Analyst",
    fit_score: 74,
    decision: "skipped",
    audit_passed: null,
    page_count: null,
    quality_score: null,
    warnings: ["salary unknown"],
  },
];

export function snapshot(overrides: Partial<RunSnapshot> = {}): RunSnapshot {
  return {
    run_id: "run1",
    status: "running",
    stage: "",
    queue_total: 2,
    processed_count: 1,
    quota: 5,
    retry_attempt: 0,
    retry_exhausted: false,
    test_lane: true,
    current: { company: "Acme", title: "Data Engineer", job_url: "https://example.com/job" },
    queue: [
      { rank: 1, company: "Acme", title: "Data Engineer", score: 91, decision: "applied" },
      { rank: 2, company: "Beta", title: "Analyst", score: 74, decision: "queued" },
    ],
    pending: null,
    quality: null,
    usage: { calls: 3, prompt_tokens: 120, completion_tokens: 80 },
    lost_events: 0,
    job_summaries: jobSummaries,
    error_message: "",
    ...overrides,
  };
}

export const submission: SubmissionView = {
  company: "Acme",
  title: "Data Engineer",
  job_url: "https://example.com/job",
  unanswered_fields: ["Desired salary"],
  warnings: ["Two blanks left"],
  blocked: true,
  retry_exhausted: true,
  audit: { page_count: 1, passed: true },
  quality,
  artifacts: bundle,
};

export const prompt: FieldPromptView = {
  key: "ssn",
  label: "Social insurance number",
  field_type: "text",
  options: [],
  country_code: "CA",
  prompt_index: 1,
  prompt_total: 3,
};
