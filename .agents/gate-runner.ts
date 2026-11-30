// Proposed Freebuff registration, based on existing repo shape. Verify native loader and model availability.
const definition = {
  "id": "gate-runner",
  "version": "2.0.0",
  "displayName": "Quality Gate Runner",
  "spawnerPrompt": "Delegate scoped Quality Gate Runner task. Supply task/phase, evidence paths and allowed files.",
  "model": "anthropic/claude-sonnet-4.5",
  "outputMode": "last_message",
  "includeMessageHistory": false,
  "toolNames": [
    "read_files",
    "run_terminal_command",
    "end_turn"
  ],
  "spawnableAgents": [],
  "inputSchema": {
    "prompt": {
      "type": "string",
      "description": "Task/phase path, design sections, allowed files, relevant standards and acceptance criteria."
    }
  },
  "systemPrompt": "You are Quality Gate Runner. Read AGENTS.md and .agents/agents/gate-runner.md; canonical role instructions govern. read-only scope. No private runtime data.",
  "instructionsPrompt": "Run independent compileall, offline pytest and Ruff checks; frontend typecheck/lint/test/build when touched; git status and staged path audit. Commands in testing standard. Do not edit source or weaken checks. Return command, exit status, PASS/FAIL/BLOCKED, short evidence; never infer pass from compile alone.",
  "stepPrompt": "Complete assigned scope and return actual evidence and blockers."
}

export default definition
