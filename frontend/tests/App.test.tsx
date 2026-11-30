import { test } from "node:test";
import assert from "node:assert/strict";
import { act } from "react";
import { App } from "../src/App";
import { preflight, resumes, submission } from "./fixtures";
import { cleanup, click, render, typeInto } from "./setupDom";

class FakeEventSource {
  static current: FakeEventSource | null = null;
  readonly url: string;
  readonly listeners = new Map<string, (event: MessageEvent) => void>();
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.current = this;
  }

  addEventListener(type: string, listener: (event: MessageEvent) => void): void {
    this.listeners.set(type, listener);
  }

  removeEventListener(type: string): void {
    this.listeners.delete(type);
  }

  close(): void {
    this.closed = true;
  }

  emit(kind: string, payload: unknown): void {
    act(() => {
      this.listeners.get(kind)?.(new MessageEvent(kind, { data: JSON.stringify(payload) }));
    });
  }
}

const originalFetch = globalThis.fetch;
const originalEventSource = (globalThis as unknown as Record<string, unknown>).EventSource;

interface Call {
  path: string;
  method: string;
  body: unknown;
}

type ApiReply = { status?: number; body: unknown } | Promise<{ status?: number; body: unknown }>;

function stubApi(handler: (call: Call) => ApiReply): Call[] {
  const calls: Call[] = [];
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const call: Call = {
      path: String(input),
      method: init?.method ?? "GET",
      body: init?.body ? JSON.parse(String(init.body)) : null,
    };
    calls.push(call);
    const { status = 200, body } = await handler(call);
    if (status === 204) return new Response(null, { status });
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;
  return calls;
}

function restore(): void {
  globalThis.fetch = originalFetch;
  if (originalEventSource === undefined) delete (globalThis as unknown as Record<string, unknown>).EventSource;
  else (globalThis as unknown as Record<string, unknown>).EventSource = originalEventSource;
  FakeEventSource.current = null;
}

async function flush(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const runningSnapshot = {
  run_id: "run1",
  status: "running" as const,
  stage: "",
  queue_total: 2,
  processed_count: 1,
  quota: 5,
  retry_attempt: 0,
  retry_exhausted: false,
  test_lane: true,
  current: { company: "Acme", title: "Data Engineer", job_url: "https://example.com/job" },
  queue: [],
  pending: null,
  quality: null,
  usage: { calls: 1, prompt_tokens: 10, completion_tokens: 5 },
  lost_events: 0,
  job_summaries: [],
  error_message: "",
};

test("loads preflight and starts a run over SSE", async () => {
  (globalThis as unknown as Record<string, unknown>).EventSource = FakeEventSource;
  const calls = stubApi((call) => {
    if (call.path === "/api/preflight") return { body: preflight };
    if (call.path === "/api/resumes") return { body: resumes };
    if (call.path === "/api/runs") return { status: 201, body: { run_id: "run1", snapshot: runningSnapshot } };
    return { body: {} };
  });

  try {
    const view = render(<App />);
    await flush();
    assert.match(view.container.textContent ?? "", /Set up a run/);

    typeInto(view.container.querySelector<HTMLInputElement>("#f-query"), "data engineer");
    await act(async () => {
      click(view.container.querySelector("[data-action=start]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    const created = calls.find((call) => call.path === "/api/runs");
    assert.deepEqual(created?.body, {
      resume_id: "0123456789abcdef",
      query: "data engineer",
      results_wanted: 10,
      quota: 5,
      auto_fill: true,
      new_user: false,
    });
    assert.match(view.container.textContent ?? "", /Working/);
    assert.match(view.container.textContent ?? "", /1 of 5 processed/);
    assert.equal(FakeEventSource.current?.url, "/api/runs/run1/events");
    assert.notEqual(view.container.querySelector("nav[aria-label='Run views']"), null);
  } finally {
    cleanup();
    restore();
  }
});

test("rolls back to Setup with an alert when the run cannot start", async () => {
  stubApi((call) => {
    if (call.path === "/api/preflight") return { body: preflight };
    if (call.path === "/api/resumes") return { body: resumes };
    if (call.path === "/api/runs") return { status: 409, body: { detail: "A run is already active" } };
    return { body: {} };
  });

  try {
    const view = render(<App />);
    await flush();
    await act(async () => {
      click(view.container.querySelector("[data-action=start]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    assert.match(view.container.textContent ?? "", /Set up a run/);
    assert.match(view.container.querySelector("[role=alert]")?.textContent ?? "", /A run is already active/);
  } finally {
    cleanup();
    restore();
  }
});

test("shows the review gate on an interrupt frame and pins the artifact bundle", async () => {
  (globalThis as unknown as Record<string, unknown>).EventSource = FakeEventSource;
  stubApi((call) => {
    if (call.path === "/api/preflight") return { body: preflight };
    if (call.path === "/api/resumes") return { body: resumes };
    if (call.path === "/api/runs") return { status: 201, body: { run_id: "run1", snapshot: runningSnapshot } };
    return { body: {} };
  });

  try {
    const view = render(<App />);
    await flush();
    await act(async () => {
      click(view.container.querySelector("[data-action=start]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    FakeEventSource.current?.emit("interrupt", {
      kind: "interrupt",
      seq: 2,
      interrupt: { interrupt_id: "i1", seq: 2, stage: "review_submission", review_submission: submission },
    });
    await flush();

    assert.match(view.container.textContent ?? "", /Review before you submit/);
    assert.match(view.container.textContent ?? "", /Desired salary blocked the form/);
    assert.equal(view.container.querySelectorAll("iframe").length, 1);
    assert.equal(view.container.querySelector<HTMLButtonElement>("[data-action=applied]")?.disabled, true);
  } finally {
    cleanup();
    restore();
  }
});

test("renders Done on terminal done/cancelled frames and closes the stream after ack flush", async () => {
  (globalThis as unknown as Record<string, unknown>).EventSource = FakeEventSource;
  stubApi((call) => {
    if (call.path === "/api/preflight") return { body: preflight };
    if (call.path === "/api/resumes") return { body: resumes };
    if (call.path === "/api/runs") return { status: 201, body: { run_id: "run1", snapshot: runningSnapshot } };
    if (call.path === "/api/runs/run1/events/ack") return { status: 204, body: null };
    return { body: {} };
  });

  try {
    const view = render(<App />);
    await flush();
    await act(async () => {
      click(view.container.querySelector("[data-action=start]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    FakeEventSource.current?.emit("done", { kind: "done", seq: 9, status: "cancelled" });
    await flush();
    await flush();

    assert.match(view.container.textContent ?? "", /Run complete/);
    assert.match(view.container.textContent ?? "", /Run cancelled\./);
    assert.equal(FakeEventSource.current?.closed, true);
  } finally {
    cleanup();
    restore();
  }
});

test("moves heading focus only on screen transitions and never steals focus on progress ticks", async () => {
  (globalThis as unknown as Record<string, unknown>).EventSource = FakeEventSource;
  stubApi((call) => {
    if (call.path === "/api/preflight") return { body: preflight };
    if (call.path === "/api/resumes") return { body: resumes };
    if (call.path === "/api/runs") return { status: 201, body: { run_id: "run1", snapshot: runningSnapshot } };
    return { body: {} };
  });

  try {
    const view = render(<App />);
    await flush();
    assert.equal(document.activeElement?.textContent, "Set up a run");

    await act(async () => {
      click(view.container.querySelector("[data-action=start]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(document.activeElement?.textContent, "Working");

    const cancelButton = view.container.querySelector<HTMLButtonElement>("[data-action=cancel]");
    assert.ok(cancelButton);
    cancelButton.focus();
    assert.equal(document.activeElement, cancelButton);

    FakeEventSource.current?.emit("progress", {
      kind: "progress",
      seq: 3,
      run: { ...runningSnapshot, processed_count: 2 },
    });
    FakeEventSource.current?.emit("progress", {
      kind: "progress",
      seq: 4,
      run: { ...runningSnapshot, processed_count: 3 },
    });
    await flush();
    assert.equal(document.activeElement, cancelButton);
    assert.equal(view.container.querySelectorAll("h1").length, 1);
  } finally {
    cleanup();
    restore();
  }
});

test("navigates between Working, Queue, and Workspace including Back button", async () => {
  (globalThis as unknown as Record<string, unknown>).EventSource = FakeEventSource;
  stubApi((call) => {
    if (call.path === "/api/preflight") return { body: preflight };
    if (call.path === "/api/resumes") return { body: resumes };
    if (call.path === "/api/runs") return { status: 201, body: { run_id: "run1", snapshot: runningSnapshot } };
    return { body: {} };
  });

  try {
    const view = render(<App />);
    await flush();
    await act(async () => {
      click(view.container.querySelector("[data-action=start]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    FakeEventSource.current?.emit("snapshot", {
      kind: "snapshot",
      seq: 2,
      run: {
        ...runningSnapshot,
        queue: [{ rank: 1, company: "Acme", title: "Data Engineer", score: 91, decision: "queued" }],
      },
    });
    await flush();

    const queueButton = Array.from(view.container.querySelectorAll("nav button")).find(
      (button) => button.textContent === "Queue",
    );
    assert.ok(queueButton);
    click(queueButton);
    assert.match(view.container.textContent ?? "", /Ranked jobs/);
    assert.equal(queueButton.getAttribute("aria-current"), "page");
    assert.equal(document.activeElement?.textContent, "Ranked jobs");

    click(view.container.querySelector("[data-action=select]"));
    assert.match(view.container.textContent ?? "", /Job workspace/);
    assert.equal(document.activeElement?.textContent, "Job workspace");

    click(view.container.querySelector("[data-action=back]"));
    assert.match(view.container.textContent ?? "", /Working/);
  } finally {
    cleanup();
    restore();
  }
});

test("stops the current run from the queue", async () => {
  (globalThis as unknown as Record<string, unknown>).EventSource = FakeEventSource;
  const calls = stubApi((call) => {
    if (call.path === "/api/preflight") return { body: preflight };
    if (call.path === "/api/resumes") return { body: resumes };
    if (call.path === "/api/runs") return { status: 201, body: { run_id: "run1", snapshot: runningSnapshot } };
    return { status: 204, body: null };
  });
  try {
    const view = render(<App />);
    await flush();
    await act(async () => { click(view.container.querySelector("[data-action=start]")); await new Promise((r) => setTimeout(r, 0)); });
    const queue = Array.from(view.container.querySelectorAll("nav button")).find((button) => button.textContent === "Queue");
    assert.ok(queue);
    click(queue);
    await act(async () => { click(view.container.querySelector("[data-action=stop-run]")); await new Promise((r) => setTimeout(r, 0)); });
    assert.ok(calls.some((call) => call.path === "/api/runs/run1/cancel" && call.method === "POST"));
    assert.match(view.container.textContent ?? "", /Run cancelled/);
  } finally {
    cleanup();
    restore();
  }
});

test("preserves a concurrent SSE interrupt arriving while answer() is in flight", async () => {
  (globalThis as unknown as Record<string, unknown>).EventSource = FakeEventSource;
  let releaseAnswer!: () => void;
  const answerGate = new Promise<void>((resolve) => {
    releaseAnswer = resolve;
  });

  stubApi(async (call) => {
    if (call.path === "/api/preflight") return { body: preflight };
    if (call.path === "/api/resumes") return { body: resumes };
    if (call.path === "/api/runs") return { status: 201, body: { run_id: "run1", snapshot: runningSnapshot } };
    if (call.path === "/api/runs/run1/interrupts/i1") {
      await answerGate;
      return { status: 204, body: null };
    }
    if (call.path === "/api/runs/run1") {
      return { body: { ...runningSnapshot, status: "running", pending: null } };
    }
    return { status: 204, body: null };
  });

  try {
    const view = render(<App />);
    await flush();
    await act(async () => {
      click(view.container.querySelector("[data-action=start]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    FakeEventSource.current?.emit("interrupt", {
      kind: "interrupt",
      seq: 2,
      interrupt: {
        interrupt_id: "i1",
        seq: 2,
        stage: "approve_review_job",
        approve_review_job: {
          company: "Acme",
          title: "Data Engineer",
          job_url: "https://example.com/job",
          score: 88,
          reasons: [],
        },
      },
    });
    await flush();
    assert.match(view.container.textContent ?? "", /Review this job/);

    click(view.container.querySelector("[data-action=approve]"));

    FakeEventSource.current?.emit("interrupt", {
      kind: "interrupt",
      seq: 3,
      interrupt: { interrupt_id: "i2", seq: 3, stage: "review_submission", review_submission: submission },
    });
    await flush();

    releaseAnswer();
    await flush();
    await flush();

    assert.match(view.container.textContent ?? "", /Review before you submit/);
  } finally {
    cleanup();
    restore();
  }
});

test("recovers cleanly from lost and failed runs back to Setup", async () => {
  (globalThis as unknown as Record<string, unknown>).EventSource = FakeEventSource;
  stubApi((call) => {
    if (call.path === "/api/preflight") return { body: preflight };
    if (call.path === "/api/resumes") return { body: resumes };
    if (call.path === "/api/runs") return { status: 201, body: { run_id: "run1", snapshot: runningSnapshot } };
    return { status: 204, body: null };
  });

  try {
    const view = render(<App />);
    await flush();
    await act(async () => {
      click(view.container.querySelector("[data-action=start]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    FakeEventSource.current?.emit("snapshot", {
      kind: "snapshot",
      seq: 5,
      run: { ...runningSnapshot, status: "lost" },
    });
    await flush();
    assert.match(view.container.textContent ?? "", /Run lost/);
    await act(async () => {
      click(view.container.querySelector("[data-action=another]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.match(view.container.textContent ?? "", /Set up a run/);

    await act(async () => {
      click(view.container.querySelector("[data-action=start]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    FakeEventSource.current?.emit("error", {
      kind: "error",
      seq: 6,
      message: "Ollama connection reset",
    });
    await flush();
    await flush();
    assert.match(view.container.textContent ?? "", /Run failed/);
    assert.match(view.container.querySelector("[role=alert]")?.textContent ?? "", /Ollama connection reset/);
    await act(async () => {
      click(view.container.querySelector("[data-action=another]"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.match(view.container.textContent ?? "", /Set up a run/);
  } finally {
    cleanup();
    restore();
  }
});
