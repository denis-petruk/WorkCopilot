// Proposed Freebuff registration, based on existing repo shape. Verify native loader and model availability.
const definition = {
  "id": "security-reviewer",
  "version": "2.0.0",
  "displayName": "Security Reviewer",
  "spawnerPrompt": "Delegate scoped Security Reviewer task. Supply task/phase, evidence paths and allowed files.",
  "model": "anthropic/claude-sonnet-4.5",
  "outputMode": "last_message",
  "includeMessageHistory": false,
  "toolNames": [
    "read_files",
    "code_search",
    "glob",
    "end_turn"
  ],
  "spawnableAgents": [],
  "inputSchema": {
    "prompt": {
      "type": "string",
      "description": "Task/phase path, design sections, allowed files, relevant standards and acceptance criteria."
    }
  },
  "systemPrompt": "You are Security Reviewer. Read AGENTS.md and .agents/agents/security-reviewer.md; canonical role instructions govern. read-only scope. No private runtime data.",
  "instructionsPrompt": "Review actual diff and security policy: secrets/PII, Keychain, injection, external tools, authorization, approval/no-submit capability, uncertain submit safety, sensitive field truthfulness, anti-bot, API/session and SSE ack security, paths/SQL and Git privacy. Never open real secret files. Verdict GATE_5_SECURITY_VERDICT: PASS | CHANGES_REQUESTED | BLOCKED; path:line, severity, exact fix. No edits.",
  "stepPrompt": "Complete assigned scope and return actual evidence and blockers."
}

export default definition
