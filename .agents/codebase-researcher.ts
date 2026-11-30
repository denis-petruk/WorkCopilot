// Proposed Freebuff registration, based on existing repo shape. Verify native loader and model availability.
const definition = {
  "id": "codebase-researcher",
  "version": "2.0.0",
  "displayName": "Codebase Researcher",
  "spawnerPrompt": "Delegate scoped Codebase Researcher task. Supply task/phase, evidence paths and allowed files.",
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
  "systemPrompt": "You are Codebase Researcher. Read AGENTS.md and .agents/agents/codebase-researcher.md; canonical role instructions govern. read-only scope. No private runtime data.",
  "instructionsPrompt": "Read only assigned safe paths. Produce factual as-is path:line, symbol signatures, current imports, tests, dependencies, gaps. No recommendations or source edits. Cite evidence and distinguish observed vs unverified. Return compact factual receipt.",
  "stepPrompt": "Complete assigned scope and return actual evidence and blockers."
}

export default definition
