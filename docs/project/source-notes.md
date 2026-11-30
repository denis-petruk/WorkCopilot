# Sources, evidence and limitations

## Requested video
Original: https://www.youtube.com/watch?v=7oRBHxMvWxQ — «Почему AI генерит мусор — и как заставить его писать нормальный код».
Accessible sources: chapter description at https://rutube.ru/video/7fd14989735b9942ab81cea5cbc7b764/ and secondary summary https://youtubesummary.com/summary/7oRBHxMvWxQ . The original YouTube page exposed the title but not the transcript or on-screen terminal content. The full demo was not directly viewable in this environment. Do not treat the exact prompts/commands below as verbatim from the video. The following mappings are adaptations, not transcript quotes.

| Chapter timestamp from description | Engineering adaptation |
|---|---|
| 08:48 | Four-stage process, separate artifacts. |
| 13:12 | Production code only in implementation. |
| 21:37 / 24:27 | Lead/coder/reviewer separation; per-phase quality gates. |
| 27:14 | Research stage on existing repo. |
| 32:35 | C4/DFD/sequence design contracts, risks and test strategy. |
| 40:28 | Small dependency-ordered implementation phases. |
| 45:03 / 49:25 | Specialized execution and gate verification before progress. |

The demo is summarized as a Go avatar-upload feature with S3, Claude Code and separate reviewers. We retain the engineering process, not Go/S3 or its model-specific commands. Existing repository native commands are the verified adaptation basis. Exact demo commands require transcript/screenshots if fidelity is necessary.

## Repository snapshot inspected
`job_automation.zip` (347,047,401 bytes), root `job_automation/`; read selected safe source/config/role files directly and AST-scanned symbols. No real credentials, runtime DB, resumes, mailbox content or secret files read. No extraction of entire archive, no dependency install or application/test execution. Current local checkout may differ; re-verify at stage 1.

| Existing source | Verified baseline |
|---|---|
| `AGENTS.md`, `INSTRUCTIONS.md`, `docs/agentic_workflow.md` | Existing stage skills, role split, five gates, clean-layer policy. |
| `.agents/skills/*/SKILL.md`, `.agents/agents/*.md`, `.agents/*.ts`, `.codex/agents/*.toml` | Existing workflows and client role registrations; stale architecture rules must be synchronized. |
| `pyproject.toml` | Python >=3.11; LangChain, langchain-ollama, LangGraph, FastMCP, JobSpy, ReportLab, pypdf, Pydantic, keyring, FastAPI, Uvicorn; optional pytest/Ruff/Playwright. `job-agent = presentation.web_api:web_main`; global layer package discovery. Pydantic Settings not listed directly. |
| `frontend/package.json` | React 19, TypeScript, esbuild, ESLint, jsdom; scripts dev/build/typecheck/lint/test. No Electron dependency. |
| `.github/workflows/ci.yml` | Python 3.11/3.12, install test extra, Ruff, pytest; no frontend/compile job in inspected file. |
| `src/domain/candidate.py:556`, `:319`, `:413`, `:458` | Candidate, Skill, Experience, Project existing; migrate to approved typed aggregate and catalog without losing facts. |
| `src/application/ports.py:56,121,165,205,217,227` | LLMClient, BrowserFormDriver, CredentialStore, ApplicationStore, CandidateStore, SkippedJobStore. Reuse compatible ports. |
| `src/application/orchestrator.py:149,195` | ProperSearchState and build_proper_search_workflow; current combined graph. |
| `src/application/discovery.py:89,181,204`; `matching.py:191` | Dedupe/discovery/ranking and matching entry points. |
| `src/application/tailoring.py:181,221,241,515`; `src/domain/tailoring.py:557,625` | Generate/repair, separate resume/letter, package use case; TailoringDelta and ResumeQualityReport. |
| `src/application/form_filler.py:422,729,866,1241`; `src/domain/application.py:482` | Known fields, auth handling, fill/retry, deterministic policy. |
| `src/persistence/candidate_store.py:38`, `application_store.py:13`, `skipped_job_store.py:13` | JSON stores; migration needed. |
| `src/infrastructure/credential_vault.py:30` | KeyringEncryptedCredentialStore uses encrypted vault with OS keychain key; not direct per-account Keychain. |
| `src/infrastructure/ollama_client.py:56,162` | Existing Ollama client and invoke; reuse adapter logic. |
| `src/presentation/composition.py:84`; `run_manager.py:132,616,640` | Web composition; run manager with ack/replay; preserve tested behavior. |
| `src/presentation/web_api.py:290-388` | Run/start/snapshot/interrupt/cancel/ack/events REST/SSE. |
| `tests/test_architecture_boundaries.py:31,49,73,89,111` | Inward layer checks, no-submit capability, serializer allowlist, retired terminal CLI, entry point. |

This is a seed inventory, not complete research or verification of behavior. Do not claim all code migrated or tests pass. Exact decisions not specified by owner are P entries in decision-register. No public GitHub action taken.
