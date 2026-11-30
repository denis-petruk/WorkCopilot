export const LOG_LIMIT = 2000;

export function appendLog(lines: readonly string[], line: string): string[] {
  const next = [...lines, line];
  return next.length > LOG_LIMIT ? next.slice(next.length - LOG_LIMIT) : next;
}

export interface LogsPanelProps {
  lines: readonly string[];
}

export function LogsPanel({ lines }: LogsPanelProps) {
  return (
    <div className="stack">
      <p className="faint">{`${lines.length} lines`}</p>
      <pre className="log-pre" aria-live="off">
        {lines.join("\n")}
      </pre>
    </div>
  );
}
