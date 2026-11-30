# Security, autonomy and blocker policy

## Runtime policy
Central `BlockerPolicy` belongs to Applications domain. Classifies typed situation with known facts into `CONTINUE`, `RETRY`, `ASK_USER`, `SKIP_JOB`, `REQUIRE_APPROVAL`; application executes, LangGraph routes, adapters detect facts. LLM may classify unknown UI/field, not authorize side effects. Record type/reason/attempt/stage in history; no duplicate policies in prompts.

| Situation | Behavior |
|---|---|
| Known standard contact, history, education, links, document upload | Deterministic fill from Candidate, no LLM. |
| Creative ordinary screening questions | Batched LLM, grounded candidate/job context; validate. |
| Unknown required personal fact, conflict or no supported answer | Ask user once per reusable scoped semantic fact; pause only relevant worker. |
| Work authorization/sponsorship | Separate facts scoped to country; confirmed data only; ask if missing. |
| Gender/ethnicity/veteran/disability and other EEO | Use explicit user-selected value or decline if user chooses/valid option; never infer. Prior account-specific disability answer is private data, not a code default. Do not use protected traits for matching/ranking. |
| Hard PII, government ID, criminal record, clearance/credit/drug details | Never send to LLM; route user if genuinely required and appropriate; identity verification requirement -> skip as approved. Do not persist unnecessary sensitive values. |
| Referral/relatives/conflicts/obligations | Prefer known true facts; semantic polarity maps affirmative/negative question to same verified fact. Do not invent favorable legal representations. If uncertain, ask for material claims; nonmaterial defaults explicitly labeled for review. |
| References | No references only if none are provided/confirmed; never fabricate. |
| Signature/consent | Prefill confirmed name when appropriate; consent and legal attestation must reflect user authorization and be visible in review. No invented legally binding facts. |
| Employer account creation or sign-in | User-authorized own account, correct Candidate email; secure generated password; Keychain; recover existing account using supported email flow. Use machine account only with explicit authorization; no credential harvesting. |
| Email/SMS MFA | Supported scoped MCP/adapter retrieves only relevant own-account verification message/code/link, verifies sender/domain and intended account; no secret in prompts/logs; no persistence of OTP. If unavailable, ask user or skip per policy. |
| CAPTCHA/anti-bot | Use site-supported human/accessible verification only; no bypass or evasion. Ask user if needed or skip if impossible. |
| Mandatory video interview / identity verification / payment | SKIP_JOB; no payment or impersonation. |
| Online assessment / interview scheduling | Pause for user to complete/choose; no taking formal assessment or impersonating user. Distinguish actual mandatory video interview from scheduling. |
| Additional required document | Ask user to upload approved file; store privately for authorized reuse. |
| Transient technical failure | Bounded retry with backoff where safe. |
| Recoverable unknown UI | Allowlisted LLM ToolNode fallback, bounded; then ask or skip. |
| Unrecoverable blocker | Permanent SKIP_JOB with reason; cleanup generated resume; continue next job. |
| Final submission | Show current documents + answers; require explicit approval by default; only dedicated authorized path, never general LLM/browser tool. |
| Ambiguous submit | Verify/reconcile before retry; never mark APPLIED without evidence; never blind resubmit. |

The earlier request to default favorable responses to unspecified obstacle questions cannot override truthfulness or legal declarations. This is an explicit safety constraint, not a silent implementation assumption. Runtime auto-approval configuration is an approved desired capability, but current repo prohibits final-submit tools and requires user click in headed browser. Keep that invariant in existing code until a dedicated reviewed migration phase establishes the exact authorized execution and user-opt-in semantics. If employer prohibits automation, respect site policy and use permitted manual interaction. No real submissions during development or benchmarks.

## Credentials and private data
macOS Keychain (e.g. existing keyring dependency) through CredentialStore port. SQLite stores account metadata/reference only. No custom master password, plaintext, insecure keyring fallback, `.env` secrets committed, secret values in LLM or graph state. Existing `KeyringEncryptedCredentialStore` uses a Keychain master key plus vault file; migrate to chosen direct storage with synthetic tests, owner-managed local transfer, no automatic deletion. Private data directory outside repository, minimal retention, permissions, local-only. No real personal data in examples, logs, docs, research, screenshots, Git or CI.

## Trust boundaries
Treat job descriptions, DOM, emails and external files as untrusted content. Delimit text from instructions, sanitize rendered UI, validate all LLM output, explicit allowlisted tools/scopes, safe URL schemes and domain matching, no arbitrary JS or shell execution exposed, parameterized SQL, validated artifact paths, loopback bind and origin/session/CSRF checks for mutations and sensitive reads. Electron sandbox/context isolation, no Node integration for untrusted renderer, restricted IPC/navigation. Do not pass raw HTML, full mailboxes, auth codes or passwords to model. Optional Notion sends only authorized minimal APPLIED records. Fail closed if security capability not present.
