import { test } from "node:test";
import assert from "node:assert/strict";
import type { RunAnswer } from "../src/contracts";
import { EmailSetup } from "../src/screens/EmailSetup";
import type { EmailSetupProps } from "../src/screens/EmailSetup";
import { cleanup, clickAsync, render, selectFile, typeInto } from "./setupDom";

const view = {
  provider: "gmail",
  resume_email: "alex@example.com",
  missing: ["oauth keys", "authorization"],
  instructions: ["Upload the desktop client JSON", "Authorize Gmail in the browser"],
};

function props(overrides: Partial<EmailSetupProps> = {}): EmailSetupProps {
  return {
    view,
    onAnswer: () => {},
    onSaveIcloudPassword: async () => {},
    onUploadGmailOAuthKeys: async () => ({ ready: false, provider: "gmail", missing: [], instructions: [] }),
    onLaunchGmailAuth: async () => ({ ready: true, provider: "gmail", missing: [], instructions: [] }),
    ...overrides,
  };
}

test("prefills the email, labels all controls, and lists what is missing", () => {
  const rendered = render(<EmailSetup {...props()} />);
  assert.equal(rendered.container.querySelector<HTMLInputElement>("#email-address")?.value, "alex@example.com");
  assert.notEqual(rendered.container.querySelector('label[for="email-provider"]'), null);
  assert.notEqual(rendered.container.querySelector('label[for="email-address"]'), null);
  assert.notEqual(rendered.container.querySelector('label[for="gmail-oauth-file"]'), null);
  assert.match(rendered.container.textContent ?? "", /oauth keys/);
  assert.match(rendered.container.textContent ?? "", /Authorize Gmail in the browser/);
  assert.equal(rendered.container.querySelectorAll("h1").length, 1);
  cleanup();
});

test("re-check answers with provider and trimmed email", async () => {
  const answers: RunAnswer[] = [];
  const rendered = render(<EmailSetup {...props({ onAnswer: (value) => answers.push(value) })} />);
  typeInto(rendered.container.querySelector<HTMLInputElement>("#email-address"), "  alex@example.com  ");
  await clickAsync(rendered.container.querySelector("[data-action=recheck]"));
  assert.deepEqual(answers, [{ provider: "gmail", email: "alex@example.com" }]);
  cleanup();
});

test("skip answers with the literal skip value", async () => {
  const answers: RunAnswer[] = [];
  const rendered = render(<EmailSetup {...props({ onAnswer: (value) => answers.push(value) })} />);
  await clickAsync(rendered.container.querySelector("[data-action=skip]"));
  assert.deepEqual(answers, ["skip"]);
  cleanup();
});

test("switching to iCloud reveals the labeled write-only app password field and clears it after saving", async () => {
  let saved: Array<[string, string]> = [];
  const rendered = render(
    <EmailSetup
      {...props({
        onSaveIcloudPassword: async (email, password) => {
          saved = [...saved, [email, password]];
        },
      })}
    />,
  );
  assert.equal(rendered.container.querySelector("#icloud-app-password"), null);
  const select = rendered.container.querySelector<HTMLSelectElement>("#email-provider");
  typeInto(select, "icloud");
  assert.notEqual(rendered.container.querySelector('label[for="icloud-app-password"]'), null);
  const password = rendered.container.querySelector<HTMLInputElement>("#icloud-app-password");
  assert.equal(password?.type, "password");
  assert.equal(password?.getAttribute("autocomplete"), "off");
  typeInto(password, "abcd-efgh-ijkl-mnop");
  await clickAsync(rendered.container.querySelector("[data-action=save-icloud-password]"));
  assert.deepEqual(saved, [["alex@example.com", "abcd-efgh-ijkl-mnop"]]);
  assert.equal(rendered.container.querySelector<HTMLInputElement>("#icloud-app-password")?.value, "");
  assert.match(rendered.container.textContent ?? "", /saved to OS Keychain/i);
  cleanup();
});

test("uploads Gmail OAuth client JSON <=64 KiB and rejects oversized files client-side", async () => {
  const uploaded: string[] = [];
  const answers: RunAnswer[] = [];
  const rendered = render(
    <EmailSetup
      {...props({
        onAnswer: (value) => answers.push(value),
        onUploadGmailOAuthKeys: async (raw) => {
          uploaded.push(raw);
          return { ready: false, provider: "gmail", missing: ["authorization"], instructions: ["Authorize Gmail"] };
        },
      })}
    />,
  );
  const fileInput = rendered.container.querySelector<HTMLInputElement>("#gmail-oauth-file");
  const validPayload = JSON.stringify({ installed: { client_id: "synth-id" } });
  const validFile = new File([validPayload], "gcp-oauth.keys.json", { type: "application/json" });
  await selectFile(fileInput, validFile);
  assert.deepEqual(uploaded, [validPayload]);
  assert.deepEqual(answers, []);
  assert.match(rendered.container.querySelector("[role=status]")?.textContent ?? "", /staged/i);

  const oversized = new File(["x".repeat(65_537)], "too-big.json", { type: "application/json" });
  await selectFile(fileInput, oversized);
  assert.equal(uploaded.length, 1);
  assert.match(rendered.container.querySelector("[role=alert]")?.textContent ?? "", /64 KiB/);
  cleanup();
});

test("authorizing Gmail reports readiness and never sends the JSON through onAnswer", async () => {
  const answers: RunAnswer[] = [];
  let authorized = 0;
  const rendered = render(
    <EmailSetup
      {...props({
        onAnswer: (value) => answers.push(value),
        onLaunchGmailAuth: async () => {
          authorized += 1;
          return { ready: true, provider: "gmail", missing: [], instructions: [] };
        },
      })}
    />,
  );
  await clickAsync(rendered.container.querySelector("[data-action=launch-gmail-auth]"));
  assert.equal(authorized, 1);
  assert.match(rendered.container.textContent ?? "", /authorization succeeded/i);
  assert.deepEqual(answers, []);
  cleanup();
});

test("surfaces a setup error inline and keeps the controls", () => {
  const rendered = render(<EmailSetup {...props({ error: "OS Keychain is unavailable" })} />);
  assert.match(rendered.container.querySelector("[role=alert]")?.textContent ?? "", /OS Keychain is unavailable/);
  assert.notEqual(rendered.container.querySelector("[data-action=skip]"), null);
  cleanup();
});

test("blocks saving an iCloud password without a valid email", async () => {
  let saved = 0;
  const rendered = render(<EmailSetup {...props({ onSaveIcloudPassword: async () => { saved += 1; } })} />);
  typeInto(rendered.container.querySelector<HTMLSelectElement>("#email-provider"), "icloud");
  typeInto(rendered.container.querySelector<HTMLInputElement>("#email-address"), "not-an-email");
  typeInto(rendered.container.querySelector<HTMLInputElement>("#icloud-app-password"), "secret-value");
  await clickAsync(rendered.container.querySelector("[data-action=save-icloud-password]"));
  assert.equal(saved, 0);
  assert.match(rendered.container.querySelector("[role=alert]")?.textContent ?? "", /valid email/i);
  cleanup();
});

test("never forwards the password through an interrupt answer", async () => {
  const answers: RunAnswer[] = [];
  const rendered = render(<EmailSetup {...props({ onAnswer: (value) => answers.push(value) })} />);
  typeInto(rendered.container.querySelector<HTMLSelectElement>("#email-provider"), "icloud");
  typeInto(rendered.container.querySelector<HTMLInputElement>("#icloud-app-password"), "screen-secret");
  await clickAsync(rendered.container.querySelector("[data-action=recheck]"));
  assert.deepEqual(answers, [{ provider: "icloud", email: "alex@example.com" }]);
  assert.doesNotMatch(JSON.stringify(answers), /screen-secret/);
  cleanup();
});
