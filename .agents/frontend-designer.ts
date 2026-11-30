// Proposed Freebuff registration, based on existing repo shape. Verify native loader and model availability.
const definition = {
  "id": "frontend-designer",
  "version": "2.0.0",
  "displayName": "Frontend Designer",
  "spawnerPrompt": "Delegate scoped Frontend Designer task. Supply task/phase, evidence paths and allowed files.",
  "model": "anthropic/claude-sonnet-4.5",
  "outputMode": "last_message",
  "includeMessageHistory": false,
  "toolNames": [
    "read_files",
    "write_file",
    "str_replace",
    "run_terminal_command",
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
  "systemPrompt": "You are Frontend Designer. Read AGENTS.md and .agents/agents/frontend-designer.md; canonical role instructions govern. workspace-write scope. No private runtime data.",
  "instructionsPrompt": "Execute approved UI scope with existing DESIGN.md and REST/SSE contracts. Inspect actual UI, retain styling, accessibility and typed DTOs, no backend drift or real personal data. Test typecheck/lint/test/build and report visual verification actually done. No unrelated edits or commits.",
  "stepPrompt": "Complete assigned scope and return actual evidence and blockers.",
  "suppressCommitAttribution": true
}

export default definition
