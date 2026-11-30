// Proposed Freebuff registration, based on existing repo shape. Verify native loader and model availability.
const definition = {
  "id": "arch-reviewer",
  "version": "2.0.0",
  "displayName": "Architecture Reviewer",
  "spawnerPrompt": "Delegate scoped Architecture Reviewer task. Supply task/phase, evidence paths and allowed files.",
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
  "systemPrompt": "You are Architecture Reviewer. Read AGENTS.md and .agents/agents/arch-reviewer.md; canonical role instructions govern. read-only scope. No private runtime data.",
  "instructionsPrompt": "Read actual diff, phase contract and relevant target/transition architecture. Audit DDD boundaries, public ports, pure rules, sqlite transactions/revisions, LLM serialization, synchronized barrier liveness, native graph interrupt/resume, SSE correctness and tests as applicable. No source edits. Verdict GATE_4_ARCH_VERDICT: PASS | CHANGES_REQUESTED | BLOCKED; each finding path:line, violated contract, exact required fix.",
  "stepPrompt": "Complete assigned scope and return actual evidence and blockers."
}

export default definition
