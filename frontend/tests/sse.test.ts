import { test } from "node:test";
import assert from "node:assert/strict";
import { connectSse, type EventSourceLike } from "../src/api/sse";
import type { RunSnapshot, SseFrame } from "../src/contracts";

class FakeSource implements EventSourceLike {
  readonly listeners = new Map<string, (event: MessageEvent) => void>();
  closed = false;
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  addEventListener(type: string, listener: (event: MessageEvent) => void): void {
    this.listeners.set(type, listener);
  }

  removeEventListener(type: string): void {
    this.listeners.delete(type);
  }

  close(): void {
    this.closed = true;
  }

  emit(type: string, payload: unknown): void {
    this.listeners.get(type)?.(new MessageEvent(type, { data: JSON.stringify(payload) }));
  }
}

function snapshot(overrides: Partial<RunSnapshot> = {}): RunSnapshot {
  return {
    run_id: "r1",
    status: "running",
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
    ...overrides,
  };
}

async function eventually(predicate: () => boolean, timeoutMs = 500): Promise<void> {
  const started = Date.now();
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) throw new Error("condition not met in time");
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
}

test("subscribes to every named event and dispatches parsed frames", () => {
  const source = new FakeSource();
  const frames: SseFrame[] = [];
  connectSse("r1", {
    onEvent: (frame) => frames.push(frame),
    onSnapshot: () => {},
    getSnapshot: async () => snapshot(),
  }, { createSource: () => source, acknowledge: async () => {} });
  assert.deepEqual([...source.listeners.keys()].sort(), [
    "done",
    "error",
    "interrupt",
    "progress",
    "quality",
    "snapshot",
  ]);
  source.emit("progress", { kind: "progress", seq: 1, processed: 1 });
  source.emit("quality", { kind: "quality", seq: 2, quality: {} });
  assert.deepEqual(frames.map((frame) => frame.seq), [1, 2]);
});

test("delivers snapshot frames once and ignores replays", () => {
  const source = new FakeSource();
  const frames: SseFrame[] = [];
  const snapshots: RunSnapshot[] = [];
  connectSse("r1", {
    onEvent: (frame) => frames.push(frame),
    onSnapshot: (item) => snapshots.push(item),
    getSnapshot: async () => snapshot(),
  }, { createSource: () => source, acknowledge: async () => {} });
  source.emit("snapshot", { kind: "snapshot", seq: 5, run: snapshot() });
  source.emit("progress", { kind: "progress", seq: 4 });
  assert.equal(snapshots.length, 1);
  assert.equal(frames.length, 0);
});

test("forces a snapshot when events were lost", async () => {
  const source = new FakeSource();
  let calls = 0;
  connectSse("r1", {
    onEvent: () => {},
    onSnapshot: () => {},
    getSnapshot: async () => {
      calls += 1;
      return snapshot({ lost_events: 3 });
    },
  }, { createSource: () => source, acknowledge: async () => {} });
  source.emit("snapshot", { kind: "snapshot", seq: 7, run: snapshot({ lost_events: 3 }) });
  await eventually(() => calls >= 2);
});

test("recovers from a reconnect after the first event", async () => {
  const source = new FakeSource();
  let calls = 0;
  connectSse("r1", {
    onEvent: () => {},
    onSnapshot: () => {},
    getSnapshot: async () => {
      calls += 1;
      return snapshot();
    },
  }, { createSource: () => source, acknowledge: async () => {} });
  source.emit("progress", { kind: "progress", seq: 2 });
  source.onopen?.(new Event("open"));
  await eventually(() => calls >= 1);
});

test("acknowledges handled frames in order and retries a failed acknowledgement", async () => {
  const source = new FakeSource();
  let release!: () => void;
  const first = new Promise<void>((resolve) => { release = resolve; });
  const seqs: number[] = [];
  let calls = 0;
  const acknowledge = async (seq: number): Promise<void> => {
    calls += 1;
    seqs.push(seq);
    if (calls === 1) {
      await first;
      return;
    }
    if (calls === 2) throw new Error("offline");
  };
  const handled: number[] = [];
  const connection = connectSse("r1", {
    onEvent: (frame) => handled.push(frame.seq),
    onSnapshot: () => {},
    getSnapshot: async () => snapshot(),
  }, { createSource: () => source, acknowledge });

  source.emit("interrupt", { kind: "interrupt", seq: 1 });
  source.emit("done", { kind: "done", seq: 2 });
  assert.deepEqual(handled, [1, 2]);
  assert.equal(calls, 1);
  release();
  await eventually(() => calls >= 2);
  source.onopen?.(new Event("open"));
  await eventually(() => calls >= 3);
  assert.deepEqual(seqs, [1, 2, 2]);
  connection.close();
});

test("does not acknowledge an event whose handler throws", () => {
  const source = new FakeSource();
  let calls = 0;
  connectSse("r1", {
    onEvent: () => { throw new Error("failure"); },
    onSnapshot: () => {},
    getSnapshot: async () => snapshot(),
  }, { createSource: () => source, acknowledge: async () => { calls += 1; } });
  assert.throws(() => source.emit("interrupt", { kind: "interrupt", seq: 1 }));
  assert.equal(calls, 0);
});

test("close removes every listener and closes the source", () => {
  const source = new FakeSource();
  const connection = connectSse("r1", {
    onEvent: () => {},
    onSnapshot: () => {},
    getSnapshot: async () => snapshot(),
  }, { createSource: () => source, acknowledge: async () => {} });
  connection.close();
  assert.equal(source.listeners.size, 0);
  assert.equal(source.closed, true);
});

test("closeAfterFlush drains pending acknowledgements first", async () => {
  const source = new FakeSource();
  const acked: number[] = [];
  const connection = connectSse("r1", {
    onEvent: () => {},
    onSnapshot: () => {},
    getSnapshot: async () => snapshot(),
  }, {
    createSource: () => source,
    acknowledge: async (seq) => {
      await new Promise((resolve) => setTimeout(resolve, 5));
      acked.push(seq);
    },
  });
  source.emit("done", { kind: "done", seq: 9 });
  connection.closeAfterFlush();
  await eventually(() => source.closed);
  assert.deepEqual(acked, [9]);
});

test("closeAfterFlush invoked inside a terminal onEvent waits for the terminal seq ack", async () => {
  const source = new FakeSource();
  let releaseAck!: () => void;
  const ackPending = new Promise<void>((resolve) => { releaseAck = resolve; });
  const acked: number[] = [];
  const connection = connectSse("r1", {
    onEvent: (frame) => {
      if (frame.kind === "done") connection.closeAfterFlush();
    },
    onSnapshot: () => {},
    getSnapshot: async () => snapshot(),
  }, {
    createSource: () => source,
    acknowledge: async (seq) => {
      await ackPending;
      acked.push(seq);
    },
  });

  source.emit("done", { kind: "done", seq: 12 });
  assert.equal(source.closed, false);
  releaseAck();
  await eventually(() => source.closed);
  assert.deepEqual(acked, [12]);
});
