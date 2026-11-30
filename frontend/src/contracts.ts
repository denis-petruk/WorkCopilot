export const METRIC_KEYS = [
  "truthfulness",
  "evidence_coverage",
  "metric_density",
  "jd_term_coverage",
  "term_discipline",
  "ats_text_ratio",
  "cliche_free",
  "section_completeness",
] as const;
export type MetricKey = (typeof METRIC_KEYS)[number];

export const STAGES = [
  "configure_email_mcp",
  "approve_review_job",
  "collect_single_field",
  "review_submission",
] as const;
export type Stage = (typeof STAGES)[number];

export const RUN_STATUSES = ["idle", "running", "waiting", "done", "failed", "cancelled", "lost"] as const;
export type RunStatus = (typeof RUN_STATUSES)[number];

export const ARTIFACT_KINDS = ["resume", "cover_letter"] as const;
export type ArtifactKind = (typeof ARTIFACT_KINDS)[number];

export const EVENT_KINDS = ["progress", "quality", "interrupt", "error", "done", "snapshot"] as const;
export type EventKind = (typeof EVENT_KINDS)[number];

export interface RunRequest {
  resume_id: string;
  query: string;
  results_wanted: number;
  quota: number;
  auto_fill: boolean;
  new_user: boolean;
}

export interface ResumeSummary {
  resume_id: string;
  filename: string;
  size_bytes: number;
  modified_at: string;
}

export interface Preflight {
  ollama: boolean;
  ollama_detail: string;
  playwright: boolean;
  models: Record<string, string>;
  num_ctx: number;
  test_lane: boolean;
}

export interface MaintenanceResult {
  cleaned: boolean;
  candidate_reset: boolean;
}

export interface EmailSetupResult {
  ready: boolean;
  provider: string;
  missing: string[];
  instructions: string[];
}

export interface MetricView {
  key: MetricKey;
  value: number;
  floor: number;
  passed: boolean;
  hard: boolean;
}

export interface QualityView {
  score: number;
  hard_floors_passed: boolean;
  metrics: MetricView[];
  repair_hints: string[];
}

export interface UsageView {
  calls: number;
  prompt_tokens: number;
  completion_tokens: number;
}

export interface ArtifactRef {
  artifact_id: string;
  filename: string;
  kind: ArtifactKind;
}

export interface Bundle {
  resume: ArtifactRef;
  cover_letter: ArtifactRef | null;
}

export type QueueDecision = "queued" | "applied" | "skipped";

export interface QueueRowView {
  rank: number;
  company: string;
  title: string;
  score: number;
  decision: QueueDecision;
}

export interface RunJobSummary {
  company: string;
  title: string;
  fit_score: number;
  decision: QueueDecision;
  audit_passed: boolean | null;
  page_count: number | null;
  quality_score: number | null;
  warnings: string[];
}

export interface CurrentJobView {
  company: string;
  title: string;
  job_url: string;
}

export interface AuditView {
  page_count: number;
  passed: boolean;
}

export interface ReviewJobView {
  company: string;
  title: string;
  job_url: string;
  score: number;
  reasons: string[];
}

export interface FieldPromptView {
  key: string;
  label: string;
  field_type: string;
  options: string[];
  country_code: "CA" | "US" | null;
  prompt_index: number;
  prompt_total: number;
}

export interface EmailMcpView {
  provider: string;
  resume_email: string;
  missing: string[];
  instructions: string[];
}

export interface SubmissionView {
  company: string;
  title: string;
  job_url: string;
  unanswered_fields: string[];
  warnings: string[];
  blocked: boolean;
  retry_exhausted: boolean;
  audit: AuditView | null;
  quality: QualityView | null;
  artifacts: Bundle | null;
}

export type StageView =
  | { stage: "approve_review_job"; approve_review_job: ReviewJobView }
  | { stage: "collect_single_field"; collect_single_field: FieldPromptView }
  | { stage: "configure_email_mcp"; configure_email_mcp: EmailMcpView }
  | { stage: "review_submission"; review_submission: SubmissionView };

export interface InterruptView {
  interrupt_id: string;
  seq: number;
  stage: Stage;
  approve_review_job?: ReviewJobView | null;
  collect_single_field?: FieldPromptView | null;
  configure_email_mcp?: EmailMcpView | null;
  review_submission?: SubmissionView | null;
}

export interface RunSnapshot {
  run_id: string;
  status: RunStatus;
  stage: string;
  queue_total: number;
  processed_count: number;
  quota: number;
  retry_attempt: number;
  retry_exhausted: boolean;
  test_lane: boolean;
  current: CurrentJobView | null;
  queue: QueueRowView[];
  pending: InterruptView | null;
  quality: QualityView | null;
  usage: UsageView;
  lost_events: number;
  job_summaries: RunJobSummary[];
  error_message: string;
}

export type RunAnswer =
  | "skip"
  | "retry"
  | { value: string }
  | { provider: "gmail" | "icloud"; email: string }
  | { approved: boolean }
  | { outcome: "applied"; acknowledged_manual_submit: true }
  | { outcome: "skipped" | "blocked"; reason?: string };

export interface SseFrame {
  kind: EventKind;
  seq: number;
  run?: RunSnapshot;
  status?: RunStatus;
  usage?: UsageView;
  job_summaries?: RunJobSummary[];
  [key: string]: unknown;
}

export const EMPTY_SNAPSHOT: RunSnapshot = {
  run_id: "",
  status: "idle",
  stage: "",
  queue_total: 0,
  processed_count: 0,
  quota: 5,
  retry_attempt: 0,
  retry_exhausted: false,
  test_lane: false,
  current: null,
  queue: [],
  pending: null,
  quality: null,
  usage: { calls: 0, prompt_tokens: 0, completion_tokens: 0 },
  lost_events: 0,
  job_summaries: [],
  error_message: "",
};
