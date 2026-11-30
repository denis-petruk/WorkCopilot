import { useEffect, useRef, useState } from "react";
import {
  answerInterrupt,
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
} from "./api/client";
import { connectSse, type SseConnection } from "./api/sse";
import {
  EMPTY_SNAPSHOT,
  type Bundle,
  type InterruptView,
  type Preflight,
  type ResumeSummary,
  type RunAnswer,
  type RunRequest,
  type RunSnapshot,
  type SseFrame,
  type Stage,
} from "./contracts";
import { Approve } from "./screens/Approve";
import { Done, LostScreen } from "./screens/Done";
import { EmailSetup } from "./screens/EmailSetup";
import { Failed } from "./screens/Failed";
import { appendLog } from "./screens/LogsPanel";
import { Question } from "./screens/Question";
import { Queue } from "./screens/Queue";
import { Retrying } from "./screens/Retrying";
import { Review } from "./screens/Review";
import { Searching } from "./screens/Searching";
import { Setup } from "./screens/Setup";
import { Workspace } from "./screens/Workspace";
import { screenKey as deriveScreenKey, type ScreenKey, type View } from "./screenKey";
import { AppShell } from "./ui/AppShell";
import { Inspector } from "./ui/Inspector";
import { RunRail } from "./ui/RunRail";
import { useHeadingFocus } from "./ui/useHeadingFocus";

function messageOf(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

export function App() {
  const [snapshot, setSnapshot] = useState<RunSnapshot>(EMPTY_SNAPSHOT);
  const [preflight, setPreflight] = useState<Preflight | null>(null);
  const [resumes, setResumes] = useState<ResumeSummary[]>([]);
  const [bundle, setBundle] = useState<Bundle | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [outcome, setOutcome] = useState<"applied" | "skipped">("skipped");
  const [view, setView] = useState<View>("setup");
  const [starting, setStarting] = useState(false);
  const [startupError, setStartupError] = useState("");
  const [answerError, setAnswerError] = useState("");
  const [cancelError, setCancelError] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const streamRef = useRef<SseConnection | null>(null);
  const jobKeyRef = useRef("");

  const screenKey = deriveScreenKey(view, snapshot);

  useHeadingFocus(screenKey, [screenKey]);

  useEffect(() => {
    return () => {
      streamRef.current?.close();
      streamRef.current = null;
    };
  }, []);

  async function refreshSetup(): Promise<void> {
    try {
      const [nextPreflight, nextResumes] = await Promise.all([getPreflight(), listResumes()]);
      setPreflight(nextPreflight);
      setResumes(nextResumes);
      setView("setup");
    } catch {
      setPreflight(null);
      setResumes([]);
      setView("setup");
    }
  }

  useEffect(() => {
    void refreshSetup();
  }, []);

  function log(line: string): void {
    setLogs((current) => appendLog(current, line));
  }

  function handleFrame(frame: SseFrame): void {
    if (frame.kind === "progress" && frame.run) {
      const next = frame.run;
      const jobKey = next.current ? `${next.current.company}|${next.current.title}` : "";
      if (jobKey !== jobKeyRef.current) {
        jobKeyRef.current = jobKey;
        setBundle(null);
      }
      setSnapshot(next);
    }
    if (frame.kind === "quality" && frame.quality) {
      setSnapshot((current) => ({ ...current, quality: frame.quality as RunSnapshot["quality"] }));
    }
    if (frame.kind === "interrupt" && frame.interrupt) {
      const interrupt = frame.interrupt as InterruptView;
      setSnapshot((current) => ({ ...current, pending: interrupt, status: "waiting" }));
      if (interrupt.review_submission?.artifacts) setBundle(interrupt.review_submission.artifacts);
    }
    if (frame.kind === "done") {
      const nextStatus: RunSnapshot["status"] = frame.status === "cancelled" ? "cancelled" : "done";
      setSnapshot((current) => ({
        ...current,
        status: nextStatus,
        pending: null,
        ...(Array.isArray(frame.job_summaries) ? { job_summaries: frame.job_summaries } : {}),
        ...(frame.usage ? { usage: frame.usage } : {}),
      }));
      setView("done");
      streamRef.current?.closeAfterFlush();
    }
    if (frame.kind === "error") {
      const message = typeof frame.message === "string" ? frame.message : "Run failed";
      setSnapshot((current) => ({ ...current, status: "failed", pending: null, error_message: message }));
      streamRef.current?.closeAfterFlush();
    }
    if (typeof frame.message === "string") {
      log(frame.message);
    } else if (frame.kind !== "done" && frame.kind !== "interrupt") {
      log(`${frame.kind} #${frame.seq}`);
    }
  }

  function handleSnapshot(next: RunSnapshot): void {
    setSnapshot(next);
    if (next.status === "lost") setView("lost");
    if (next.pending?.review_submission?.artifacts) setBundle(next.pending.review_submission.artifacts);
    if (next.status === "done" || next.status === "failed" || next.status === "cancelled" || next.status === "lost") {
      streamRef.current?.closeAfterFlush();
    }
  }

  async function startRun(request: RunRequest): Promise<void> {
    if (starting) return;
    setStartupError("");
    setAnswerError("");
    setBundle(null);
    setLogs([]);
    setStarting(true);
    setView("searching");
    streamRef.current?.close();
    streamRef.current = null;
    try {
      const created = await createRun(request);
      setSnapshot(created);
      streamRef.current = connectSse(created.run_id, {
        onEvent: handleFrame,
        onSnapshot: handleSnapshot,
        getSnapshot: () => getSnapshot(created.run_id),
      });
    } catch (error) {
      setView("setup");
      setStartupError(messageOf(error, "Cannot start run"));
    } finally {
      setStarting(false);
    }
  }

  async function answer(stage: Stage, value: RunAnswer): Promise<void> {
    const interrupt = snapshot.pending;
    if (!interrupt) return;
    setAnswerError("");
    try {
      await answerInterrupt(snapshot.run_id, interrupt.interrupt_id, stage, value);
      const isOutcome = typeof value === "object" && value !== null && "outcome" in value;
      if (stage === "review_submission" && isOutcome) {
        setOutcome(value.outcome === "applied" ? "applied" : "skipped");
        const fresh = await getSnapshot(snapshot.run_id);
        const nextPending =
          fresh.pending?.interrupt_id === interrupt.interrupt_id ? null : fresh.pending;
        setSnapshot((current) => {
          const preservedPending =
            nextPending ??
            (current.pending && current.pending.interrupt_id !== interrupt.interrupt_id
              ? current.pending
              : null);
          return {
            ...fresh,
            pending: preservedPending,
            status: preservedPending ? "waiting" : fresh.status,
          };
        });
        if (nextPending?.review_submission?.artifacts) {
          setBundle(nextPending.review_submission.artifacts);
        }
        setView(
          fresh.status === "done" || fresh.status === "cancelled"
            ? "done"
            : fresh.status === "lost"
              ? "lost"
              : "searching",
        );
      } else {
        setSnapshot((current) =>
          current.pending?.interrupt_id === interrupt.interrupt_id
            ? { ...current, pending: null, status: "running" }
            : current,
        );
      }
    } catch (error) {
      setAnswerError(messageOf(error, "Answer rejected"));
    }
  }

  async function cancel(): Promise<void> {
    if (!snapshot.run_id || cancelling) return;
    setCancelling(true);
    setCancelError("");
    try {
      await cancelRun(snapshot.run_id);
      streamRef.current?.closeAfterFlush();
      setOutcome("skipped");
      setSnapshot((current) => ({ ...current, status: "cancelled", pending: null }));
      setView("done");
    } catch (error) {
      setCancelError(messageOf(error, "Could not stop the run"));
    } finally {
      setCancelling(false);
    }
  }

  function startAnother(): void {
    streamRef.current?.close();
    streamRef.current = null;
    jobKeyRef.current = "";
    setSnapshot(EMPTY_SNAPSHOT);
    setBundle(null);
    setLogs([]);
    setOutcome("skipped");
    setStartupError("");
    setAnswerError("");
    setCancelError("");
    setView("setup");
    void refreshSetup();
  }

  const runActive = snapshot.status === "running" || snapshot.status === "waiting";
  const showNav = runActive && view !== "setup";
  const pending = snapshot.pending;

  function interruptScreen(interrupt: InterruptView) {
    if (interrupt.stage === "approve_review_job" && interrupt.approve_review_job) {
      return (
        <Approve
          job={interrupt.approve_review_job}
          error={answerError}
          onAnswer={(value) => void answer("approve_review_job", value)}
        />
      );
    }
    if (interrupt.stage === "collect_single_field" && interrupt.collect_single_field) {
      return (
        <Question
          prompt={interrupt.collect_single_field}
          error={answerError}
          onAnswer={(value) => void answer("collect_single_field", value)}
        />
      );
    }
    if (interrupt.stage === "configure_email_mcp" && interrupt.configure_email_mcp) {
      return (
        <EmailSetup
          view={interrupt.configure_email_mcp}
          error={answerError}
          onAnswer={(value) => void answer("configure_email_mcp", value)}
          onSaveIcloudPassword={saveIcloudPassword}
          onUploadGmailOAuthKeys={uploadGmailOAuthKeys}
          onLaunchGmailAuth={launchGmailAuth}
        />
      );
    }
    if (interrupt.review_submission) {
      return (
        <Review
          runId={snapshot.run_id}
          submission={interrupt.review_submission}
          fallbackQuality={snapshot.quality}
          fallbackBundle={bundle}
          error={answerError}
          onAnswer={(value) => void answer("review_submission", value)}
        />
      );
    }
    return <Searching snapshot={snapshot} error="Unsupported interrupt stage" onCancel={() => void cancel()} />;
  }

  function renderScreen(key: ScreenKey) {
    if (key === "setup") {
      return (
        <Setup
          preflight={preflight}
          resumes={resumes}
          error={startupError}
          starting={starting}
          onStart={(request) => void startRun(request)}
          onRefresh={() => void refreshSetup()}
          onCleanCache={cleanCache}
          onResetCandidate={resetCandidate}
        />
      );
    }
    if (key === "lost") return <LostScreen runId={snapshot.run_id} onStartAnother={startAnother} />;
    if (key === "done") return <Done snapshot={snapshot} outcome={outcome} onStartAnother={startAnother} />;
    if (key === "failed") {
      return (
        <Failed
          message={snapshot.error_message || answerError || "The run stopped before finishing."}
          onStartAnother={startAnother}
        />
      );
    }
    if (key === "queue") return <Queue rows={snapshot.queue} onSelectJob={() => setView("workspace")} />;
    if (key === "workspace") {
      return (
        <Workspace
          runId={snapshot.run_id}
          bundle={bundle}
          quality={snapshot.quality}
          snapshot={snapshot}
          logs={logs}
          onBack={() => setView("searching")}
        />
      );
    }
    if (pending) return interruptScreen(pending);
    if (key === "retrying") return <Retrying snapshot={snapshot} onCancel={() => void cancel()} />;
    return <Searching snapshot={snapshot} error={answerError} onCancel={() => void cancel()} />;
  }

  const showInspector =
    screenKey === "searching" ||
    screenKey === "retrying" ||
    screenKey === "queue" ||
    screenKey === "workspace" ||
    screenKey.startsWith("interrupt:");

  return (
    <AppShell
      status={snapshot.status}
      rail={
        showNav ? (
          <RunRail
            view={view}
            onView={(next) => setView(next)}
            onStop={() => void cancel()}
            cancelling={cancelling}
            snapshot={snapshot}
          />
        ) : null
      }
      inspector={showInspector ? <Inspector snapshot={snapshot} /> : null}
    >
      {cancelError ? (
        <div className="run-error banner" role="alert">
          {cancelError}
        </div>
      ) : null}
      {renderScreen(screenKey)}
    </AppShell>
  );
}
