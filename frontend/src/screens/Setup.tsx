import { useEffect, useState } from "react";
import type { MaintenanceResult, Preflight, ResumeSummary, RunRequest } from "../contracts";
import { Panel } from "../ui/Panel";
import { ScreenFrame } from "../ui/ScreenFrame";

export interface SetupProps {
  preflight: Preflight | null;
  resumes: readonly ResumeSummary[];
  error?: string;
  starting?: boolean;
  onStart(request: RunRequest): void;
  onRefresh(): void;
  onCleanCache(): Promise<MaintenanceResult>;
  onResetCandidate(): Promise<MaintenanceResult>;
}

export function Setup({
  preflight,
  resumes,
  error = "",
  starting = false,
  onStart,
  onRefresh,
  onCleanCache,
  onResetCandidate,
}: SetupProps) {
  const [selected, setSelected] = useState<string>(resumes[0]?.resume_id ?? "");
  const [query, setQuery] = useState<string>("");
  const [resultsWanted, setResultsWanted] = useState<string>("10");
  const [quota, setQuota] = useState<string>("5");
  const [autoFill, setAutoFill] = useState<boolean>(true);
  const [newUser, setNewUser] = useState<boolean>(false);

  const [maintBusy, setMaintBusy] = useState<boolean>(false);
  const [maintStatus, setMaintStatus] = useState<string>("");
  const [maintError, setMaintError] = useState<string>("");
  const [confirmReset, setConfirmReset] = useState<boolean>(false);

  useEffect(() => {
    if (resumes.length === 0) {
      setSelected("");
    } else if (!resumes.some((item) => item.resume_id === selected)) {
      setSelected(resumes[0]?.resume_id ?? "");
    }
  }, [resumes, selected]);

  const preflightFailed = !preflight || !preflight.ollama || !preflight.playwright;
  const failures: Array<{ label: string; detail: string }> = [];
  if (!preflight?.ollama) {
    failures.push({
      label: "Ollama",
      detail: preflight?.ollama_detail || "Preflight unavailable",
    });
  }
  if (!preflight?.playwright) {
    failures.push({
      label: "Playwright",
      detail: "Chromium dependency missing",
    });
  }

  const startDisabled = starting || selected === "" || preflightFailed;

  function handleStart() {
    if (startDisabled) return;
    onStart({
      resume_id: selected,
      query: query.trim(),
      results_wanted: Number(resultsWanted),
      quota: Number(quota),
      auto_fill: autoFill,
      new_user: newUser,
    });
  }

  async function handleCleanCache() {
    setMaintBusy(true);
    setMaintError("");
    setMaintStatus("");
    try {
      await onCleanCache();
      setMaintStatus("Cache cleaned. Applications and candidate profile were preserved.");
    } catch (err) {
      setMaintError(err instanceof Error ? err.message : "Failed to clean cache");
    } finally {
      setMaintBusy(false);
    }
  }

  async function handleConfirmReset() {
    setMaintBusy(true);
    setMaintError("");
    setMaintStatus("");
    try {
      await onResetCandidate();
      setConfirmReset(false);
      setMaintStatus("Candidate profile reset and cache cleaned. Applications were preserved.");
    } catch (err) {
      setMaintError(err instanceof Error ? err.message : "Failed to reset candidate");
    } finally {
      setMaintBusy(false);
    }
  }

  return (
    <ScreenFrame
      coordinate="01 / SETUP"
      title="Set up a run"
      meta="Résumé · readiness · search"
      actions={
        <button
          type="button"
          className="primary"
          data-action="start"
          disabled={startDisabled}
          onClick={handleStart}
        >
          {starting ? "Starting..." : "Start"}
        </button>
      }
    >
      <p className="muted">Choose one résumé. Results and applications are written locally.</p>

      {error ? (
        <div role="alert" className="banner">
          {error}
        </div>
      ) : null}

      {preflight?.test_lane ? (
        <p>
          <span className="chip review">Synthetic test lane</span>
        </p>
      ) : null}

      <Panel title="Résumés" note={`${resumes.length} available`}>
        <div className="table-wrap" role="region" aria-label="Résumés" tabIndex={0}>
          <table>
            <caption>Résumés</caption>
            <thead>
              <tr>
                <th>Select</th>
                <th>Résumé file</th>
                <th>Size</th>
                <th>Last modified</th>
              </tr>
            </thead>
            <tbody>
              {resumes.length === 0 ? (
                <tr>
                  <td colSpan={4} className="muted">
                    No résumés found in data/. Add a .pdf, .docx, .md, or .txt résumé and refresh.
                  </td>
                </tr>
              ) : (
                resumes.map((resume) => {
                  const radioId = `resume-${resume.resume_id}`;
                  return (
                    <tr key={resume.resume_id} data-resume={resume.resume_id}>
                      <td>
                        <label className="radio-target" htmlFor={radioId}>
                          <input
                            id={radioId}
                            type="radio"
                            name="resume"
                            value={resume.resume_id}
                            checked={resume.resume_id === selected}
                            aria-label={`Select résumé ${resume.filename}`}
                            onChange={() => setSelected(resume.resume_id)}
                          />
                        </label>
                      </td>
                      <td>{resume.filename}</td>
                      <td>{`${Math.max(1, Math.round(resume.size_bytes / 1024))} KB`}</td>
                      <td>{new Date(resume.modified_at).toISOString().slice(0, 10)}</td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </Panel>

      {failures.length > 0 ? (
        <Panel title="Readiness checks" note={`${failures.length} blocked`}>
          <div className="table-wrap" role="region" aria-label="Readiness checks" tabIndex={0}>
            <table data-failures="true">
              <caption>Readiness checks</caption>
              <thead>
                <tr>
                  <th scope="col">Check</th>
                  <th scope="col">Detail</th>
                  <th scope="col">
                    <span className="visually-hidden">Action</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {failures.map((item) => (
                  <tr key={item.label} data-failure={item.label}>
                    <th scope="row">{item.label}</th>
                    <td>{item.detail}</td>
                    <td>
                      <button
                        type="button"
                        data-action="refresh"
                        aria-label={`Retry ${item.label} check`}
                        onClick={onRefresh}
                      >
                        Retry
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      ) : null}

      <Panel title="Search">
        <div className="grid-3">
          <div>
            <label htmlFor="f-query">Search query or direct job URL</label>
            <input
              id="f-query"
              type="text"
              name="query"
              maxLength={400}
              value={query}
              placeholder="e.g. Backend Engineer Toronto or https://..."
              aria-describedby="f-query-hint"
              onChange={(event) => setQuery(event.target.value)}
            />
            <p id="f-query-hint" className="faint">
              Enter a search query or paste a direct https:// job posting URL.
            </p>
          </div>
          <div>
            <label htmlFor="f-results_wanted">Jobs to find</label>
            <input
              id="f-results_wanted"
              type="number"
              name="results_wanted"
              min={1}
              max={50}
              value={resultsWanted}
              onChange={(event) => setResultsWanted(event.target.value)}
            />
          </div>
          <div>
            <label htmlFor="f-quota">Application limit</label>
            <input
              id="f-quota"
              type="number"
              name="quota"
              min={1}
              max={25}
              value={quota}
              onChange={(event) => setQuota(event.target.value)}
            />
          </div>
        </div>

        <div className="row">
          <label className="check-label" htmlFor="f-auto_fill">
            <input
              id="f-auto_fill"
              type="checkbox"
              name="auto_fill"
              checked={autoFill}
              onChange={(event) => setAutoFill(event.target.checked)}
            />
            <span>Auto-fill forms</span>
          </label>
          <label className="check-label" htmlFor="f-new_user">
            <input
              id="f-new_user"
              type="checkbox"
              name="new_user"
              checked={newUser}
              onChange={(event) => setNewUser(event.target.checked)}
            />
            <span>Re-extract candidate profile</span>
          </label>
        </div>
      </Panel>

      <p className="faint">
        This app never submits applications. You review and submit in the browser.
      </p>

      <details className="disclosure">
        <summary>Maintenance</summary>
        <div className="disclosure-body stack">
          <p className="faint">
            Clean local cache or reset the extracted candidate profile when no run is active.
          </p>
          {maintError ? (
            <div role="alert" className="banner">
              {maintError}
            </div>
          ) : null}
          {maintStatus ? (
            <p role="status" className="banner info">
              {maintStatus}
            </p>
          ) : null}
          <div className="row">
            <button
              type="button"
              data-action="clean-cache"
              disabled={maintBusy}
              onClick={() => void handleCleanCache()}
            >
              Clean cache
            </button>
            {!confirmReset ? (
              <button
                type="button"
                data-action="reset-candidate"
                disabled={maintBusy}
                onClick={() => {
                  setMaintError("");
                  setMaintStatus("");
                  setConfirmReset(true);
                }}
              >
                Reset candidate
              </button>
            ) : (
              <div className="row" data-confirm-reset="true">
                <span className="muted">Clear saved candidate profile and cache?</span>
                <button
                  type="button"
                  className="primary"
                  data-action="confirm-reset-candidate"
                  disabled={maintBusy}
                  onClick={() => void handleConfirmReset()}
                >
                  Confirm reset candidate
                </button>
                <button
                  type="button"
                  data-action="cancel-reset-candidate"
                  disabled={maintBusy}
                  onClick={() => setConfirmReset(false)}
                >
                  Cancel
                </button>
              </div>
            )}
          </div>
        </div>
      </details>
    </ScreenFrame>
  );
}
