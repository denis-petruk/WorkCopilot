import { useState, type ChangeEvent } from "react";
import type { EmailMcpView, EmailSetupResult, RunAnswer } from "../contracts";
import { Panel } from "../ui/Panel";
import { ScreenFrame } from "../ui/ScreenFrame";

const MAX_OAUTH_BYTES = 65_536;

export interface EmailSetupProps {
  view: EmailMcpView;
  error?: string;
  onAnswer(value: RunAnswer): void;
  onSaveIcloudPassword(email: string, appPassword: string): Promise<void>;
  onUploadGmailOAuthKeys(oauthKeysJson: string): Promise<EmailSetupResult>;
  onLaunchGmailAuth(): Promise<EmailSetupResult>;
}

function readFileAsText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : "");
    reader.onerror = () => reject(new Error("Could not read selected file"));
    reader.readAsText(file);
  });
}

export function EmailSetup({
  view,
  error = "",
  onAnswer,
  onSaveIcloudPassword,
  onUploadGmailOAuthKeys,
  onLaunchGmailAuth,
}: EmailSetupProps) {
  const [provider, setProvider] = useState<"gmail" | "icloud">(
    view.provider === "icloud" ? "icloud" : "gmail",
  );
  const [email, setEmail] = useState<string>(view.resume_email);
  const [appPassword, setAppPassword] = useState<string>("");
  const [setupStatus, setSetupStatus] = useState<EmailSetupResult | null>(null);
  const [busy, setBusy] = useState<boolean>(false);
  const [localError, setLocalError] = useState<string>("");
  const [notice, setNotice] = useState<string>("");

  const missing = setupStatus ? setupStatus.missing : view.missing;
  const instructions = setupStatus ? setupStatus.instructions : view.instructions;
  const activeError = localError || error;

  async function handleSaveIcloudPassword() {
    const trimmedEmail = email.trim();
    const secret = appPassword;
    if (!trimmedEmail || !trimmedEmail.includes("@")) {
      setLocalError("Enter a valid email address before saving the iCloud app-specific password.");
      return;
    }
    if (!secret.trim()) {
      setLocalError("Enter an iCloud app-specific password.");
      return;
    }
    setBusy(true);
    setLocalError("");
    setNotice("");
    try {
      await onSaveIcloudPassword(trimmedEmail, secret);
      setNotice("iCloud app-specific password saved to OS Keychain. Click Re-check to continue.");
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "Could not save iCloud password");
    } finally {
      setAppPassword("");
      setBusy(false);
    }
  }

  async function handleGmailKeysUpload(event: ChangeEvent<HTMLInputElement>) {
    const input = event.target;
    const file = input.files?.[0];
    if (!file) return;
    setLocalError("");
    setNotice("");
    if (file.size > MAX_OAUTH_BYTES) {
      setLocalError("Google OAuth client JSON must be 64 KiB or smaller.");
      input.value = "";
      return;
    }
    setBusy(true);
    try {
      const rawJson = await readFileAsText(file);
      const result = await onUploadGmailOAuthKeys(rawJson);
      setSetupStatus(result);
      setNotice(
        result.ready
          ? "Gmail OAuth is ready. Click Re-check to continue."
          : "Gmail OAuth client JSON staged. Authorize Gmail to finish setup.",
      );
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "Could not upload Gmail OAuth keys");
    } finally {
      input.value = "";
      setBusy(false);
    }
  }

  async function handleAuthorizeGmail() {
    setBusy(true);
    setLocalError("");
    setNotice("");
    try {
      const result = await onLaunchGmailAuth();
      setSetupStatus(result);
      setNotice(
        result.ready
          ? "Gmail authorization succeeded. Click Re-check to continue."
          : "Gmail authorization finished; review any remaining items below.",
      );
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "Gmail OAuth authorization failed");
    } finally {
      setBusy(false);
    }
  }

  function handleRecheck() {
    const trimmedEmail = email.trim();
    if (!trimmedEmail || !trimmedEmail.includes("@")) {
      setLocalError("Enter a valid verification email address.");
      return;
    }
    setLocalError("");
    onAnswer({ provider, email: trimmedEmail });
  }

  return (
    <ScreenFrame
      coordinate="09 / EMAIL"
      title="Email verification"
      meta={`${provider} · ${missing.length > 0 ? `${missing.length} missing` : "ready"}`}
      actions={
        <>
          <button
            type="button"
            className="primary"
            data-action="recheck"
            disabled={busy}
            onClick={handleRecheck}
          >
            Re-check
          </button>
          <button type="button" data-action="skip" disabled={busy} onClick={() => onAnswer("skip")}>
            Skip email setup
          </button>
        </>
      }
    >
      <p className="muted">
        {missing.length > 0
          ? `${provider} needs: ${missing.join(", ")}`
          : `${provider} verification reader is ready to re-check.`}
      </p>

      {activeError ? (
        <div role="alert" className="banner">
          {activeError}
        </div>
      ) : null}

      {notice ? (
        <p role="status" className="banner info">
          {notice}
        </p>
      ) : null}

      {instructions.length > 0 ? (
        <Panel title="Instructions">
          <ul>
            {instructions.map((line, idx) => (
              <li key={`${idx}-${line}`}>{line}</li>
            ))}
          </ul>
        </Panel>
      ) : null}

      <div className="row">
        <div>
          <label htmlFor="email-provider">Email provider</label>
          <select
            id="email-provider"
            value={provider}
            onChange={(event) => {
              setProvider(event.target.value === "icloud" ? "icloud" : "gmail");
              setLocalError("");
              setNotice("");
            }}
          >
            <option value="gmail">Gmail</option>
            <option value="icloud">iCloud</option>
          </select>
        </div>
        <div>
          <label htmlFor="email-address">Verification email</label>
          <input
            id="email-address"
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </div>
      </div>

      {provider === "icloud" ? (
        <div key="icloud" className="stack" data-email-setup="icloud">
          <Panel title="iCloud Keychain setup" note="Keychain only">
            <p className="faint">
              Write-only: saved directly to OS Keychain and never stored in run state or logs.
            </p>
            <div className="row">
              <div>
                <label htmlFor="icloud-app-password">iCloud app-specific password</label>
                <input
                  id="icloud-app-password"
                  type="password"
                  autoComplete="off"
                  value={appPassword}
                  onChange={(event) => setAppPassword(event.target.value)}
                />
              </div>
              <div>
                <button
                  type="button"
                  data-action="save-icloud-password"
                  disabled={busy}
                  onClick={() => void handleSaveIcloudPassword()}
                >
                  Save to Keychain
                </button>
              </div>
            </div>
          </Panel>
        </div>
      ) : (
        <div key="gmail" className="stack" data-email-setup="gmail">
          <Panel title="Gmail OAuth setup" note="Local files only">
            <p className="faint">
              Upload your Google OAuth desktop/web client JSON (max 64 KiB), then authorize Gmail.
            </p>
            <div className="row">
              <div>
                <label htmlFor="gmail-oauth-file">Google OAuth client JSON</label>
                <input
                  id="gmail-oauth-file"
                  type="file"
                  accept=".json,application/json"
                  disabled={busy}
                  onChange={(event) => void handleGmailKeysUpload(event)}
                />
              </div>
              <div>
                <button
                  type="button"
                  data-action="launch-gmail-auth"
                  disabled={busy}
                  onClick={() => void handleAuthorizeGmail()}
                >
                  Authorize Gmail
                </button>
              </div>
            </div>
          </Panel>
        </div>
      )}
    </ScreenFrame>
  );
}
