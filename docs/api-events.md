# API, EventBus, and Desktop Contracts

> **Scope / Area:** Possible future REST/SSE API, internal `EventBus`, `RunManager`, and the desktop Electron trust boundary
> **Product Stage:** Possible improvement, not planned (owner decision 2026-12-12); like the desktop shell
> **Claim Status:** `absent`: nothing in this document exists in `job_automation/`. There is no `presentation/` package, no FastAPI route, no `EventBus`, no `RunManager`, no `frontend/`, and `fastapi`/`uvicorn` are not in `pyproject.toml`.
> **Owner:** `API maintainer`
> **Applicable Decision & Acceptance IDs:** `A03`, `A15`, `A18`, `AC36`, `AC41`, `AC42`, `P06` (all superseded for planning by the 2026-12-12 decision)
> **Current Links:** [README.md](../README.md) · [architecture.md](./architecture.md) · [workflow.md](./workflow.md) · [persistence.md](./persistence.md) · [security.md](./security.md) · [source-notes.md](./source-notes.md)

---

## 1. Status

The application is a terminal program (`python -m job_automation`). A FastAPI REST/SSE layer, an in-process `EventBus`, a `RunManager`, an Electron/React desktop shell and its trust boundary are a **possible improvement, not planned**. Run control is implemented as a LangGraph state graph (`orchestration/run_graph.py`) with `interrupt` points for CAPTCHA, document review, final review, and resolve (see [workflow.md](./workflow.md)), not as an API.

## 2. Brief sketch (non-binding)

If an API is ever built it would be a loopback-only FastAPI layer over the same use cases: REST commands carrying an idempotency key and expected revision, authoritative snapshots, and SSE as a non-authoritative notification transport with a monotonic per-run cursor and replay. Events would be emitted only after the SQLite commit. Public payloads would exclude secrets, hard PII, raw employer HTML and absolute filesystem paths. None of this is a contract today; the detailed earlier design is superseded and is not retained in this repository.
