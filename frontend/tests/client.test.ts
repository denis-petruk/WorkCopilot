import { test } from "node:test";
import assert from "node:assert/strict";
import {
  ApiError,
  acknowledgeEvent,
  answerInterrupt,
  artifactUrl,
  cancelRun,
  cleanCache,
  createRun,
  getPreflight,
  getSnapshot,
  launchGmailAuth,
  listResumes,
  resetCandidate,
  saveIcloudPassword,
  uploadGmailOAuthKeys,
} from "../src/api/client";

const originalFetch = globalThis.fetch;

function stubFetch(handler: () => Promise<Response>): Array<[string, RequestInit]> {
  const calls: Array<[string, RequestInit]> = [];
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    calls.push([String(input), init ?? {}]);
    return handler();
  }) as typeof fetch;
  return calls;
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function restore(): void {
  globalThis.fetch = originalFetch;
}

test("returns the snapshot nested in the run creation response", async () => {
  const snapshotBody = { run_id: "run-1", status: "running", usage: { calls: 0 } };
  stubFetch(async () => jsonResponse(201, { run_id: "run-1", snapshot: snapshotBody }));
  try {
    const created = await createRun({
      resume_id: "0123456789abcdef",
      query: "",
      results_wanted: 10,
      quota: 5,
      auto_fill: true,
      new_user: false,
    });
    assert.deepEqual(created, snapshotBody);
  } finally {
    restore();
  }
});

test("uses same-origin credentials and relative paths for preflight, resumes, and snapshot", async () => {
  let step = 0;
  const calls = stubFetch(async () => {
    step += 1;
    if (step === 1) return jsonResponse(200, { ollama: true });
    if (step === 2) return jsonResponse(200, [{ resume_id: "abc", filename: "alex-resume.pdf" }]);
    return jsonResponse(200, { run_id: "run 1", status: "running" });
  });
  try {
    await getPreflight();
    const list = await listResumes();
    const snap = await getSnapshot("run 1");
    assert.equal(list.length, 1);
    assert.equal(snap.run_id, "run 1");
    assert.deepEqual(
      calls.map(([path]) => path),
      ["/api/preflight", "/api/resumes", "/api/runs/run%201"],
    );
    for (const [, init] of calls) {
      assert.equal(init.credentials, "same-origin");
    }
  } finally {
    restore();
  }
});

test("maps 404, 409, 422, and 503 to typed ApiError codes", async () => {
  try {
    stubFetch(async () => jsonResponse(404, { detail: "Run not found" }));
    await assert.rejects(
      getSnapshot("missing"),
      (error: unknown) =>
        error instanceof ApiError &&
        error.code === "not_found" &&
        error.status === 404 &&
        error.message === "Run not found",
    );

    stubFetch(async () => jsonResponse(409, { detail: "A run is already active" }));
    await assert.rejects(
      createRun({
        resume_id: "0123456789abcdef",
        query: "",
        results_wanted: 10,
        quota: 5,
        auto_fill: true,
        new_user: false,
      }),
      (error: unknown) =>
        error instanceof ApiError &&
        error.code === "conflict" &&
        error.status === 409 &&
        error.message === "A run is already active",
    );

    stubFetch(async () => jsonResponse(422, { detail: [{ msg: "bad" }] }));
    await assert.rejects(
      listResumes(),
      (error: unknown) =>
        error instanceof ApiError && error.code === "validation" && error.status === 422 && error.message === "bad",
    );

    stubFetch(async () => jsonResponse(503, { detail: "Keychain unavailable" }));
    await assert.rejects(
      saveIcloudPassword("alex@icloud.com", "pw"),
      (error: unknown) =>
        error instanceof ApiError &&
        error.code === "http" &&
        error.status === 503 &&
        error.message === "Keychain unavailable",
    );
  } finally {
    restore();
  }
});

test("reports network failures as ApiError", async () => {
  stubFetch(async () => Promise.reject(new Error("offline")));
  try {
    await assert.rejects(
      getPreflight(),
      (error: unknown) => error instanceof ApiError && error.code === "network" && error.status === 0,
    );
  } finally {
    restore();
  }
});

test("sends interrupt answers, cancellations, and event acknowledgements and tolerates 204", async () => {
  const calls = stubFetch(async () => new Response(null, { status: 204 }));
  try {
    await answerInterrupt("run 1", "i/2", "review_submission", { outcome: "skipped", reason: "pay" });
    await cancelRun("run 1");
    await acknowledgeEvent("run 1", 7);

    assert.deepEqual(
      calls.map(([path, init]) => [path, init.method, JSON.parse(String(init.body))]),
      [
        [
          "/api/runs/run%201/interrupts/i%2F2",
          "POST",
          { stage: "review_submission", value: { outcome: "skipped", reason: "pay" } },
        ],
        ["/api/runs/run%201/cancel", "POST", {}],
        ["/api/runs/run%201/events/ack", "POST", { seq: 7 }],
      ],
    );
  } finally {
    restore();
  }
});

test("builds encoded artifact URLs", () => {
  assert.equal(artifactUrl("r 1", "a/b"), "/api/runs/r%201/artifacts/a%2Fb");
});

test("calls the maintenance endpoints", async () => {
  const calls = stubFetch(async () => jsonResponse(200, { cleaned: true, candidate_reset: false }));
  try {
    const result = await cleanCache();
    assert.deepEqual(result, { cleaned: true, candidate_reset: false });
    await resetCandidate();
    assert.deepEqual(
      calls.map(([path]) => path),
      ["/api/maintenance/clean", "/api/maintenance/reset-candidate"],
    );
  } finally {
    restore();
  }
});

test("posts write-only iCloud passwords and Gmail OAuth payloads", async () => {
  let status = 204;
  const calls = stubFetch(async () =>
    status === 204
      ? new Response(null, { status })
      : jsonResponse(200, { ready: false, provider: "gmail", missing: [], instructions: [] }),
  );
  try {
    await saveIcloudPassword("alex@icloud.com", "abcd-efgh-ijkl-mnop");
    const [path, init] = calls[0] ?? ["", {}];
    assert.equal(path, "/api/email-setup/icloud-password");
    assert.deepEqual(JSON.parse(String(init.body)), {
      email: "alex@icloud.com",
      app_password: "abcd-efgh-ijkl-mnop",
    });

    status = 200;
    await uploadGmailOAuthKeys('{"installed":{}}');
    await launchGmailAuth();
    assert.deepEqual(
      calls.slice(1).map(([entry]) => entry),
      ["/api/email-setup/gmail-oauth-keys", "/api/email-setup/gmail-auth"],
    );
  } finally {
    restore();
  }
});
