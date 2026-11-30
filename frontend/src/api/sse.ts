import type { RunSnapshot, SseFrame } from "../contracts";
import { acknowledgeEvent } from "./client";

const EVENT_NAMES = ["progress", "quality", "interrupt", "error", "done", "snapshot"] as const;

export interface EventSourceLike {
  addEventListener(type: string, listener: (event: MessageEvent) => void): void;
  removeEventListener(type: string, listener: (event: MessageEvent) => void): void;
  close(): void;
  onopen: ((event: Event) => void) | null;
  onerror: ((event: Event) => void) | null;
}

export interface SseHandlers {
  onEvent(frame: SseFrame): void;
  onSnapshot(snapshot: RunSnapshot): void;
  getSnapshot(): Promise<RunSnapshot>;
}

export interface SseDeps {
  createSource?: (url: string) => EventSourceLike;
  acknowledge?: (seq: number) => Promise<void>;
}

export interface SseConnection {
  close(): void;
  closeAfterFlush(): void;
}

export function streamUrl(runId: string): string {
  return `/api/runs/${encodeURIComponent(runId)}/events`;
}

export function connectSse(runId: string, handlers: SseHandlers, deps: SseDeps = {}): SseConnection {
  const factory = deps.createSource ?? ((url: string) => new EventSource(url, { withCredentials: true }) as EventSourceLike);
  const source = factory(streamUrl(runId));
  let lastSeq = 0;
  const listeners = new Map<string, (event: MessageEvent) => void>();
  const acknowledge = deps.acknowledge ?? ((seq: number) => acknowledgeEvent(runId, seq));
  const pending: number[] = [];
  let sending = false;
  let closed = false;
  let closingAfterFlush = false;
  let dispatching = false;
  let retry: ReturnType<typeof setTimeout> | undefined;

  function teardown(): void {
    if (closed) return;
    closed = true;
    if (retry !== undefined) {
      clearTimeout(retry);
      retry = undefined;
    }
    for (const [name, listener] of listeners) source.removeEventListener(name, listener);
    listeners.clear();
    source.close();
  }

  async function flush(): Promise<void> {
    if (sending || closed || pending.length === 0) {
      if (closingAfterFlush && !dispatching && !sending && pending.length === 0) teardown();
      return;
    }
    sending = true;
    try {
      while (!closed && pending.length > 0) {
        const next = pending[0];
        if (next === undefined) break;
        await acknowledge(next);
        pending.shift();
      }
    } catch {
      if (!closed) retry = setTimeout(() => { retry = undefined; void flush(); }, 1000);
    } finally {
      sending = false;
      if (closingAfterFlush && !dispatching && pending.length === 0) teardown();
    }
  }

  function queueAck(seq: number): void {
    if (!Number.isSafeInteger(seq) || seq <= 0 || pending.includes(seq)) return;
    pending.push(seq);
    void flush();
  }

  async function recover(): Promise<void> {
    try {
      const snapshot = await handlers.getSnapshot();
      handlers.onSnapshot(snapshot);
      if (snapshot.lost_events > 0) {
        const refreshed = await handlers.getSnapshot();
        handlers.onSnapshot(refreshed);
      }
    } catch {
      // A failed recovery leaves the stream connected; the next event retries.
    }
  }

  for (const name of EVENT_NAMES) {
    const listener = (event: MessageEvent): void => {
      let frame: SseFrame;
      try {
        frame = JSON.parse(String(event.data)) as SseFrame;
      } catch {
        return;
      }
      if (closed || frame.seq <= lastSeq) return;
      dispatching = true;
      try {
        if (name === "snapshot" && frame.run) {
          handlers.onSnapshot(frame.run);
          if (frame.run.lost_events > 0) void recover();
        } else {
          handlers.onEvent(frame);
        }
        lastSeq = frame.seq;
        queueAck(frame.seq);
      } catch (error) {
        teardown();
        throw error;
      } finally {
        dispatching = false;
      }
      if (closingAfterFlush && !sending && pending.length === 0) {
        teardown();
      }
    };
    listeners.set(name, listener);
    source.addEventListener(name, listener);
  }

  source.onopen = () => {
    if (retry !== undefined) { clearTimeout(retry); retry = undefined; }
    void flush();
    if (lastSeq > 0) void recover();
  };
  source.onerror = () => {
    // EventSource reconnects on its own and replays from Last-Event-ID.
  };

  return {
    close(): void {
      teardown();
    },
    closeAfterFlush(): void {
      closingAfterFlush = true;
      if (!dispatching && !sending && pending.length === 0) teardown();
    },
  };
}
