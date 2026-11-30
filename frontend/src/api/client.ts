import type {
  EmailSetupResult,
  MaintenanceResult,
  Preflight,
  ResumeSummary,
  RunAnswer,
  RunRequest,
  RunSnapshot,
  Stage,
} from "../contracts";

export type ApiErrorCode = "conflict" | "validation" | "not_found" | "network" | "http";

export class ApiError extends Error {
  readonly status: number;
  readonly code: ApiErrorCode;

  constructor(status: number, code: ApiErrorCode, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

function codeFor(status: number): ApiErrorCode {
  if (status === 409) return "conflict";
  if (status === 422) return "validation";
  if (status === 404) return "not_found";
  return "http";
}

function messageFrom(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail.length > 0 && detail.length <= 300) {
    return detail;
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0];
    if (first && typeof first === "object" && "msg" in first) {
      const msg = (first as { msg: unknown }).msg;
      if (typeof msg === "string" && msg.length > 0 && msg.length <= 300) {
        return msg;
      }
    }
  }
  return fallback;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(init.headers ?? {}) },
    });
  } catch (error) {
    throw new ApiError(0, "network", error instanceof Error ? error.message : "Network error");
  }
  if (!response.ok) {
    let detail: unknown = null;
    try {
      const body: unknown = await response.json();
      if (body && typeof body === "object" && "detail" in body) {
        detail = (body as { detail: unknown }).detail;
      }
    } catch {
      detail = null;
    }
    throw new ApiError(response.status, codeFor(response.status), messageFrom(detail, response.statusText));
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export function getPreflight(): Promise<Preflight> {
  return request<Preflight>("/api/preflight");
}

export function listResumes(): Promise<ResumeSummary[]> {
  return request<ResumeSummary[]>("/api/resumes");
}

export function cleanCache(): Promise<MaintenanceResult> {
  return request<MaintenanceResult>("/api/maintenance/clean", {
    method: "POST",
    body: "{}",
  });
}

export function resetCandidate(): Promise<MaintenanceResult> {
  return request<MaintenanceResult>("/api/maintenance/reset-candidate", {
    method: "POST",
    body: "{}",
  });
}

export function saveIcloudPassword(email: string, appPassword: string): Promise<void> {
  return request<void>("/api/email-setup/icloud-password", {
    method: "POST",
    body: JSON.stringify({ email, app_password: appPassword }),
  });
}

export function uploadGmailOAuthKeys(oauthKeysJson: string): Promise<EmailSetupResult> {
  return request<EmailSetupResult>("/api/email-setup/gmail-oauth-keys", {
    method: "POST",
    body: JSON.stringify({ oauth_keys_json: oauthKeysJson }),
  });
}

export function launchGmailAuth(): Promise<EmailSetupResult> {
  return request<EmailSetupResult>("/api/email-setup/gmail-auth", {
    method: "POST",
    body: "{}",
  });
}

export async function createRun(body: RunRequest): Promise<RunSnapshot> {
  const result = await request<{ run_id: string; snapshot: RunSnapshot }>(
    "/api/runs",
    { method: "POST", body: JSON.stringify(body) },
  );
  return result.snapshot;
}

export function getSnapshot(runId: string): Promise<RunSnapshot> {
  return request<RunSnapshot>(`/api/runs/${encodeURIComponent(runId)}`);
}

export function answerInterrupt(runId: string, interruptId: string, stage: Stage, value: RunAnswer): Promise<void> {
  return request<void>(
    `/api/runs/${encodeURIComponent(runId)}/interrupts/${encodeURIComponent(interruptId)}`,
    { method: "POST", body: JSON.stringify({ stage, value }) },
  );
}

export function cancelRun(runId: string): Promise<void> {
  return request<void>(`/api/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST", body: "{}" });
}

export function artifactUrl(runId: string, artifactId: string): string {
  return `/api/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(artifactId)}`;
}

export function acknowledgeEvent(runId: string, seq: number): Promise<void> {
  return request<void>(
    `/api/runs/${encodeURIComponent(runId)}/events/ack`,
    { method: "POST", body: JSON.stringify({ seq }) },
  );
}
