# Architecture: architecture-migration

**Status:** APPROVED — Gate 1 owner approval recorded 2026-11-29.
**Source research:** [`research.md`](research.md) (current checkout, 2026-11-29).
**Decision IDs:** A01–A24 approved; P01–P08 approved at Gate 1 (2026-11-29); D01–D02 deferred.
**Approval evidence:** owner instruction “Approve Design”, Freebuff session, 2026-11-29; Gate 1 receipt in §15.2. This design makes no production, test, manifest or CI change.

> **Authority:** `docs/project/decision-register.md` is normative. **A** decisions are approved behavior; **P** items are resolved below and were ratified at Gate 1 on 2026-11-29; **D** items are deferred.

---

## 1. Scope, goals and non-goals

### 1.1 Scope

Migrate the existing local `job_automation` application to the approved domain-first DDD + Hexagonal modular monolith without losing the working behavior documented in `research.md`. The migration covers candidate/skills, discovery/matching, tailoring, applications/forms, orchestration, persistence, REST/SSE, frontend compatibility, credentials and tests. It does not rewrite the UI or invent product behavior.

### 1.2 Goals

1. One active, revisioned Candidate aggregate with stable identities and an explicit re-extraction merge.
2. One native SQLite database with versioned migrations, CAS updates and permanent APPLIED/SKIPPED history.
3. A pure qualification resolver with A09 thresholds and a versioned scoring policy.
4. Exactly two graph types: `TailoringGraph` and `ApplicationGraph`; native `InMemorySaver` only.
5. Two Application Workers, two tailoring workers, a ready queue and one synchronized shared LLM batch.
6. One shared LLM Gateway with one active inference, priority and bounded failure handling.
7. A central deterministic `BlockerPolicy` and preserved no-submit safety.
8. REST/SSE compatibility, including ack/replay, gap recovery and pinned critical frames.
9. Private filesystem/keychain storage outside Git; synthetic tests only.
10. Incremental cutover from the legacy five-layer modules, with measurable parity and rollback.

### 1.3 Non-goals

- Cloud backend, multi-user support, external brokers, microservices or durable graph checkpointing (`D02`).
- Benchmark dataset implementation (`D01`).
- A visual redesign or new terminal UI.
- Automated final submission, LLM/MCP submit authority, anti-bot bypass or access-control evasion.
- Rewriting every legacy file in one phase; no bulk rewrite.

### 1.4 Verified as-is summary

| Area | Research finding |
|---|---|
| Packages | Legacy `src/domain`, `application`, `infrastructure`, `persistence`, `presentation`; no `job_automation` package |
| Persistence | JSON candidate/application/skip stores and JSON cache; no SQLite, migrations or CAS |
| Graph | One 8-node `ProperSearchState` graph, `MemorySaver`, 38-entry serde; four interrupts |
| Workers | One run, one sequential job loop; no worker pool, ready queue or batch coordinator |
| LLM | `OllamaLLMClient` with one `asyncio.Lock`; no gateway/queue/priority |
| Matching | 80/20 skill weights, `<20`/`<75` cutoffs; no 50% coverage or 60 threshold |
| Candidate | Aggregate exists; no `schema_version`/`revision`, no revised-master merge |
| Skills | Name/status and heuristic equivalence; no catalog, relations or dated experience |
| Security | No submit tool; hard-PII deterministic escalation; loopback + same-origin guard; read-only MCP allowlists |
| Baseline | 379 pass, 9 fail, 4 deselected; 8 Python-3.12 annotation failures, 1 wall-clock flake |

---

## 2. C4 views

### 2.1 Context

```mermaid
flowchart LR
  U["Single local user"] --> UI["React/TypeScript UI (Electron shell approved, phase 8)"]
  UI -->|"Loopback REST commands"| API["FastAPI modular monolith"]
  API -->|"SSE events"| UI
  API --> DB[("SQLite application.db")]
  API --> FS["Private data directory"]
  API --> KC["macOS Keychain"]
  API --> LLM["Local Ollama"]
  API --> JB["JobSpy / job boards"]
  API --> ATS["Playwright / employer ATS"]
  API --> MAIL["Optional read-only Gmail/iCloud MCP"]
  API --> NOTION["Optional Notion MCP (APPLIED only)"]
```

Trust boundary: the browser/ATS content, job descriptions, email bodies and external MCP responses are untrusted data. The local UI is the only command source; it is authenticated by loopback binding, same-origin checks and, with `P06` approved, a per-process session token added in phase 8.

### 2.2 Container

```mermaid
flowchart TB
  subgraph Desktop["Local desktop"]
    R["Renderer: React 19 + TypeScript"]
    E["Electron main/preload (P06, approved)"]
  end
  subgraph Backend["One Python process"]
    API["FastAPI presentation"]
    ORCH["RunCoordinator / BatchCoordinator"]
    TG["TailoringGraph"]
    AG["ApplicationGraph x2"]
    GW["LLM Gateway (one active call)"]
    DB[("SQLite WAL")]
    FILES["Artifacts + redacted logs"]
    KEY["Keychain adapter"]
  end
  R -->|"REST/SSE"| API
  E -.->|"owns lifecycle, narrow IPC"| API
  API --> ORCH
  ORCH --> TG
  ORCH --> AG
  TG --> GW
  AG --> GW
  ORCH --> DB
  TG --> FILES
  AG --> FILES
  API --> KEY
```

### 2.3 Component ownership

Dependency direction is **`A --> B` means A depends on B**; this view must remain acyclic.

```mermaid
flowchart LR
  C["candidate"] --> S["skills"]
  C --> SH["shared"]
  S --> SH
  J["jobs"] --> SH
  M["matching"] --> C
  M --> J
  M --> S
  T["tailoring"] --> M
  T --> C
  T --> J
  A["applications"] --> T
  A --> C
  A --> J
  O["orchestration"] --> A
  O --> T
  O --> M
  P["presentation"] --> O
  I["infrastructure adapters"] -.->|"implement ports"| C
  I -.-> S
  I -.-> J
  I -.-> T
  I -.-> A
  B["bootstrap"] -.->|"constructs"| I
  B -.-> P
```

`skills` never imports `candidate`; `Candidate` imports the public `CandidateSkill`/`SkillExperience` models. `presentation` depends on orchestration/public use cases only, never on infrastructure. `bootstrap` is the sole module allowed to construct concrete adapters.

Component rules:

| Module | Owns | May depend on |
|---|---|---|
| `candidate` | Candidate aggregate, merge, profile answers, extraction use case | `shared`, `skills` catalog contract, parser/LLM ports |
| `skills` | Catalog, aliases, typed relations, pure qualification resolver | `shared`, snapshot DTOs, catalog repository port; **no import of `candidate`** |
| `jobs` | Normalized posting, identity/aliases, discovery, ranking input | `shared`, scraper/repository ports |
| `matching` | Eligibility, coverage, score, gaps, scoring policy | Candidate/Job/Skill public contracts only |
| `tailoring` | Evidence selection, delta+letter, quality, rendering | matching/candidate/job contracts, LLM/renderer ports |
| `applications` | Form policy, blockers, auth/verification, review/submission, batch | job/candidate/tailoring contracts, browser/keychain/mail ports |
| `orchestration` | Run quotas, ready queue, worker lifecycle, graphs, analyzer | applications/tailoring/matching public use cases and ports; no SQL/provider imports; no presentation import |
| `presentation` | FastAPI, DTOs, SSE, static UI | application services; no concrete adapters |
| `bootstrap` | Sole composition root and settings | every adapter, by design |
| `infrastructure` | SQLite, Ollama, Playwright, MCP, filesystem, keychain | domain port contracts |

No module imports another module's private models or repository implementation. `bootstrap.py` is the only place that constructs concrete adapters.

---

## 3. DFD

```mermaid
flowchart TD
  R["Résumé file"] --> P["ResumeParser"]
  P --> C["Candidate extraction/merge"]
  C --> CD[("candidates: id=1 JSON + revision")]
  U["User query/interests"] --> Q["SearchQuery"]
  Q --> S["JobSpy scraper"]
  S --> N["Normalize + identity/alias dedupe"]
  N --> JD[("jobs + job_aliases")]
  C --> M["Pure qualification resolver"]
  JD --> M
  M --> MD[("job_matches versioned")]
  M --> QD["Ranked ready queue"]
  QD --> T["TailoringGraph"]
  C --> T
  JD --> T
  T --> ART["Private PDF artifacts"]
  T --> A["ApplicationGraph workers"]
  A --> B["BatchCoordinator"]
  B --> G["LLM Gateway"]
  G --> O["Ollama"]
  A --> BR["Browser adapter/MCP"]
  BR --> ATS["Employer ATS"]
  A --> AD[("applications + events")]
  A --> U2["User questions / final review"]
  A --> OUT["Outcomes APPLIED / SKIPPED; unresolved SUBMISSION_UNKNOWN"]
  OUT --> REP["Run report + career analyzer"]
```

Trust annotations: `R`, `S`, `BR`/ATS responses, email bodies and user uploads are untrusted inputs. They are validated and never treated as instructions. Secrets enter only the Keychain adapter and never enter graph state, prompts, SSE frames or logs.

---

## 4. Package tree, moved symbols and dependency bridges

### 4.1 Target tree (`P01` — approved)

```text
src/job_automation/
  __init__.py
  bootstrap.py                    # sole composition root
  config.py                       # Pydantic Settings
  shared/
    ids.py                        # NewType IDs, stable-ID helpers
    errors.py                     # typed domain/application errors
    events.py                     # DomainEvent envelope
  candidate/
    models.py                     # Candidate, Employment, Position, Project, Achievement...
    merge.py                      # stable-ID merge + conflicts
    extraction.py                 # résumé -> Candidate use case
    ports.py                      # CandidateRepository, ResumeParser
    service.py
  skills/
    models.py                     # Skill, CandidateSkill, SkillRelation, SkillExperience
    catalog.py                    # seed + alias normalization + relation validation
    resolver.py                   # pure QualificationResolver
    ports.py                      # SkillRepository
  jobs/
    models.py                     # Job, Compensation, JobAlias, SearchQuery, SkippedJob
    identity.py                   # stable job identity/fingerprint/aliases
    discovery.py                  # fetch, dedupe, expansions
    ports.py                      # JobBoardScraper, JobRepository
  matching/
    models.py                     # MatchReport, gaps, scoring evidence
    policy.py                     # approved thresholds + versioned weights
    service.py                    # eligibility -> coverage -> score
  tailoring/
    models.py                     # TailoringDraft, Delta, CoverLetter, QualityReport
    quality.py                    # deterministic metrics/validators
    graph.py                      # TailoringGraph
    service.py                    # use cases
    ports.py                      # LLM/renderer/artifact ports
  applications/
    models.py                     # FormField, FieldAnswer, Application, Review...
    policy.py                     # BlockerPolicy
    graph.py                      # ApplicationGraph
    batch.py                      # BatchCoordinator
    service.py
    ports.py                      # Browser, credential, mail, repository ports
  orchestration/
    coordinator.py                # RunCoordinator
    run_manager.py                # run event buffer/ack/replay compatibility
    queue.py                      # ready queue/reservations
    graphs.py                     # graph builders/wiring
    report.py                     # end-run report + analyzer
    ports.py
  infrastructure/
    sqlite/                       # connection, migrations, repositories
    llm/                          # Ollama adapter, LLMGateway
    browser/                      # Playwright driver, MCP wrapper/factory
    mail/                         # Gmail/iCloud readers/provisioner
    fs/                           # artifact store, logs
    keychain/                     # direct Keychain credential store
    render/                       # ReportLab renderer
  presentation/
    api.py                        # FastAPI routes
    dto.py                        # Pydantic request/response contracts
    sse.py                        # event serialization/stream
    composition.py                # thin call into bootstrap for tests/dev
frontend/                         # retained React app + DESIGN.md; Electron (P06)
```

Directories are created only when they contain behavior; this is an ownership map, not a request for empty packages.

### 4.2 Legacy → target symbol map

| Legacy path | Target | Moved/owned symbols |
|---|---|---|
| `src/domain/candidate.py` | `candidate/models.py`, `skills/models.py` | `Candidate`, `Skill`, `CandidateSkill`, `Experience`→`Employment`/`Position`, `Project`, `Achievement`, `Outcome`, `Education`, `Certification`, `WorkAuthorization`, `CandidateDemographics`, `LearnedFieldAnswer`, `StoredCandidateProfile` |
| `src/domain/search.py` | `jobs/models.py`, `matching/models.py` | `SearchQuery`, `SkippedJob`, `RankedJob` |
| `src/domain/job.py` | `jobs/models.py` | `Job`, `Compensation`, posting normalizers |
| `src/domain/matching.py` | `matching/models.py` | `MatchReport` |
| `src/domain/tailoring.py` | `tailoring/models.py`, `tailoring/quality.py` | `TailoredResume`, `CoverLetter`, `TailoringDelta`, `TailoringAuditReport`, `ResumeQualityReport`, `MetricBand`, `ApplicationPackage` |
| `src/domain/application.py` | `applications/models.py`, `applications/policy.py` | `FormField`, `FieldAnswer`, `FormFillPlan`, `ProfileFieldPrompt`, `ApplicationRecord`→`Application`, `FormFillOutcome`, `RetryPolicy`, `SiteCredential`, email models, `BlockerPolicy` inputs |
| `src/application/ports.py` | per-module `ports.py` | `LLMClient`, `ResumeParser`, `ResumeLibrary`, `JobBoardScraper`, `CacheStore`, `DocumentRenderer`, `BrowserFormDriver`, `CredentialStore`, `VerificationEmailReader`, `EmailMcpProvisioner`, `ApplicationStore`, `CandidateStore`, `SkippedJobStore`, `ApplicationPackageRenderer` |
| `src/application/discovery.py` | `jobs/discovery.py` | `parse_search_query`, `deduplicate_jobs`, `fetch_jobs`, `discover_jobs`, `cleanse_and_rank_jobs` |
| `src/application/matching.py` | `matching/service.py`, `matching/policy.py` | eligibility and scoring |
| `src/application/extraction.py` | `candidate/extraction.py`, `jobs/extraction.py` | candidate interest extraction; job extraction/cache |
| `src/application/tailoring.py` | `tailoring/service.py`, `tailoring/graph.py` | context, package generation, repair, cover letter |
| `src/application/form_filler.py` | `applications/service.py` | deterministic field policy, auth, fill loop, retries |
| `src/application/orchestrator.py` | `orchestration/graphs.py`, `tailoring/graph.py`, `applications/graph.py` | state builders, interrupts, serde, graph wiring |
| `src/persistence/*` | `infrastructure/sqlite/repositories.py`, legacy import | JSON stores become migration sources; SQL repositories own new data |
| `src/infrastructure/ollama_client.py` | `infrastructure/llm/ollama.py` + `gateway.py` | adapter retained; gateway added |
| `src/infrastructure/credential_vault.py` | `infrastructure/keychain/store.py` | direct Keychain store; vault importer |
| `src/infrastructure/playwright_driver.py`, `mcp_browser_server.py` | `infrastructure/browser/` | driver + five-tool MCP |
| `src/presentation/web_api.py`, `run_manager.py`, `web_contracts.py`, `composition.py` | `presentation/api.py`, `dto.py`, `sse.py`, `bootstrap.py`, `orchestration/run_manager.py` | routes/DTOs/stream; coordinator splits from manager |
| `src/presentation/pdf_renderer.py`, `redaction.py` | `infrastructure/render/`, `infrastructure/fs/logs.py` | renderer; redaction |
| `frontend/src/*` | unchanged | UI preserved; only API additions |

### 4.3 Import rules

| Source | Allowed | Forbidden |
|---|---|---|
| `job_automation.<module>.models`/policy | `shared`, stdlib, Pydantic | infrastructure, LangGraph, SQL, browser, network, disk, other modules' private code |
| use cases/services | own domain, own ports, public contracts of other modules | concrete adapters, FastAPI, SQL, `job_automation.infrastructure` |
| infrastructure adapters | own port/domain contracts | presentation; other adapters' internals |
| presentation | application services/DTOs | SQL, browser, LLM, keychain, filesystem |
| bootstrap | everything | imported by no module except entry point/tests |

Architecture tests must enforce these rules per module and reject cycles. `bootstrap` is exempt only from the composition rule.

### 4.4 Incremental compatibility bridges (`P01`)

1. Keep `src/domain`, `src/application`, `src/infrastructure`, `src/persistence`, `src/presentation` in place during migration.
2. New code lives only in `src/job_automation/`.
3. A moved legacy symbol becomes a **one-way re-export shim** only after its target exists:
   ```python
   # src/domain/candidate.py (temporary)
   from job_automation.candidate.models import *  # noqa: F401,F403
   ```
   Old callers and tests keep their imports; new code never imports the shim.
4. The bridge is explicit in `tests/test_architecture_boundaries.py`: legacy→target allowed during a named phase; target→legacy rejected; removal milestone recorded in the phase plan.
5. `job-agent` remains `presentation.web_api:web_main` until the phase that switches entry points after parity tests; setuptools includes the new package before the switch.
6. Shims are removed in the final phase only after the integrated suite and entry-point tests pass.
7. No legacy JSON file is deleted or rewritten during development; the owner-run importer is read-only against legacy files and writes only the new DB.

---

## 5. Public contracts

Contracts below are design signatures, not implementation. They use `Protocol`/Pydantic and keyword-only dependencies.

### 5.1 Shared

```python
from typing import NewType
from enum import StrEnum

CandidateId = NewType("CandidateId", int)       # always 1
JobId = NewType("JobId", str)                   # stable content/provider identity
ApplicationId = NewType("ApplicationId", str)   # the job_id of the one application row
RunId = NewType("RunId", str)
RequestId = NewType("RequestId", str)

class ApplicationState(StrEnum):
    DISCOVERED = "DISCOVERED"
    ELIGIBLE = "ELIGIBLE"
    TAILORING = "TAILORING"
    READY = "READY"
    IN_PROGRESS = "IN_PROGRESS"
    SUBMISSION_UNKNOWN = "SUBMISSION_UNKNOWN"
    APPLIED = "APPLIED"
    SKIPPED = "SKIPPED"

class TerminalState(StrEnum):
    APPLIED = "APPLIED"
    SKIPPED = "SKIPPED"

class DomainEvent(BaseModel):
    event_id: str
    run_id: RunId
    application_id: ApplicationId | None
    kind: str
    occurred_at: datetime
    contract_version: int = 2
    payload: dict[str, Any]
```

`DomainEvent` is an internal fact, not a command. Events are published only after the corresponding state write succeeds.

### 5.2 Candidate

```python
class CandidateRecord(BaseModel):
    candidate: Candidate
    schema_version: int
    revision: int
    updated_at: datetime

class CandidateRepository(Protocol):
    def load_active(self) -> CandidateRecord | None: ...
    def save(self, candidate: Candidate, *, expected_revision: int) -> CandidateRecord: ...
    def import_legacy(self, profile: StoredCandidateProfile) -> CandidateRecord: ...

class CandidateMergeService(Protocol):
    def merge(self, existing: Candidate, extracted: Candidate) -> MergeResult: ...

class MergeResult(BaseModel):
    candidate: Candidate
    conflicts: list[MergeConflict]
    added: list[str]
    preserved: list[str]
```

Candidate model (target):

```python
class Candidate(BaseModel):
    candidate_id: Literal[1] = 1
    schema_version: Literal[2] = 2
    first_name: str
    middle_name: str | None
    last_name: str
    location: Location | None
    phone_number: str | None
    email: str | None
    links: list[SocialLink]
    employment: list[Employment]
    projects: list[Project]
    achievements: list[Achievement]
    skills: list[CandidateSkill]
    skill_experience: list[SkillExperience]
    education: list[Education]
    credentials: list[Credential]
    languages: list[str]
    interests: Interests
    work_authorizations: list[WorkAuthorization]
    demographics: CandidateDemographics
    desired_compensation: Compensation | None
    work_mode_preference: WorkMode | None
    referrals: dict[str, str]
    current_obligations: list[str]
    background_check_willingness: Literal["yes", "refuse"] = "yes"
    learned_answers: dict[str, LearnedFieldAnswer]
```

- `CandidateSkill` and `SkillExperience` are owned by `skills/models.py`; `Candidate` imports those public models, while `skills` never imports `candidate`.
- `Employment` owns `positions: list[Position]`; `Position` carries title/dates/outcomes.
- `Project` and `Achievement` are direct Candidate collections; `Achievement` may reference a position/project by stable ID; one canonical record per achievement.
- Stable IDs: content-derived hash with deterministic occurrence suffix; preserved across re-extraction, never reused for different facts.
- `Interests` replaces the previous search interests on update; the old `job_matches` rows are invalidated by candidate revision, while terminal applications remain untouched.
- Legal facts (work authorization/sponsorship) come only from explicit user/profile facts; no inferred values.

### 5.3 Skills and qualification

```python
class SkillRelationType(StrEnum):
    EQUIVALENT = "equivalent"
    PARENT_OF = "parent_of"
    RELATED = "related"

class SkillRelation(BaseModel):
    source_skill_id: str
    target_skill_id: str
    relation_type: SkillRelationType
    approved: bool
    provenance: str

class QualificationInput(BaseModel):
    candidate: QualificationCandidateSnapshot  # immutable DTO from skills/contracts.py
    job: JobRequirements
    catalog: SkillCatalogSnapshot

class QualificationResult(BaseModel):
    eligible: bool
    decision: Literal["apply", "review", "no-apply"]
    score: int
    required_coverage: float
    hard_failures: list[str]
    review_flags: list[str]
    gaps: list[SkillGap]
    evidence: list[EvidenceRef]
    scoring_version: str

def resolve_qualification(input: QualificationInput) -> QualificationResult: ...
```

Resolver rules (A06/A09):

- Equivalence and justified parent inheritance establish **presence only**, never years or proficiency.
- Related skills never establish possession; they may inform a separate score only.
- Years come from dated `SkillExperience`; overlapping intervals are merged once.
- A missing individual required skill is recorded as a gap and never triggers a user question or automatic skip by itself.
- Required coverage `< 0.50` → `no-apply`; `== 0.50` continues.
- Experience shortfall `> 2.0` years → `no-apply`; `<= 2.0` proceeds with penalty.
- Overall score `< 60` → `no-apply`; `== 60` may proceed.
- Preferred qualifications add upside only, never a penalty for absence.
- Hard legal/licence/degree equivalents are deterministic; unknown facts become `review`, never invented.

### 5.4 Jobs, discovery and matching

```python
class JobIdentity(BaseModel):
    job_id: JobId
    canonical_url: str
    provider: str | None
    provider_job_id: str | None
    fingerprint: tuple[str, str, str]   # company, title, location

class JobRepository(Protocol):
    def upsert(self, posting: NormalizedPosting, *, aliases: Sequence[JobAlias]) -> JobRecord: ...
    def find(self, identity: JobIdentity) -> JobRecord | None: ...
    def terminal_state(self, job_id: JobId) -> TerminalState | None: ...
    def excluded_job_ids(self) -> frozenset[JobId]: ...

class SearchExpansionPolicy:
    max_passes: int = 2            # aliases/adjacent titles, then related roles
    allow_geography_expansion: bool = False
    allow_seniority_leap: bool = False
```

- Discovery always completes normalization, identity/alias dedupe, prior-terminal exclusion and ranking before any tailoring.
- At most two expansions; no location expansion; seniority may expand one adjacent level only.
- APPLIED and SKIPPED are excluded before any LLM call, across restarts and candidate updates, by job identity/aliases.
- Distinct openings are preserved; only same-vacancy aliases are collapsed.
- `JobMatch` stores `candidate_revision`, `scoring_version`, score, decision, evidence/gaps.

Approved `scoring-v1` (**P02**, Gate 1, 2026-11-29):

| Component | Weight | Deterministic input |
|---|---:|---|
| Required-skill coverage | 40 | Present required skills / total required skills; hard floor 0.50 |
| Required depth | 30 | Dated years versus required level, capped; a shortfall of at most 2 years reduces this component |
| Preferred qualifications | 10 | Present preferred skills/credentials; absence is not penalized |
| Seniority/scope alignment | 10 | Title/level/scope compatibility, no seniority leap |
| Relevant recency | 10 | Recency of the evidence used for the match |

Each component is normalized to `0..1`, multiplied by its weight, and summed with half-up rounding to `0..100`. Hard blockers and A09 cutoffs are applied after scoring. The version is persisted; the legacy 80/20 policy is not silently reused.

### 5.5 Tailoring

```python
class TailoringDraft(BaseModel):
    delta: TailoringDelta
    cover_letter: CoverLetter

class TailoringService(Protocol):
    async def prepare(self, *, context: TailoringContext) -> ApplicationPackage: ...
    async def revise(self, *, package: ApplicationPackage, instruction: RevisionInstruction) -> ApplicationPackage: ...

class DocumentRenderer(Protocol):
    def render(self, *, resume: TailoredResume, letter: CoverLetter, output_dir: Path) -> RenderedArtifacts: ...

class ArtifactRepository(Protocol):
    def save(self, artifacts: RenderedArtifacts, *, application_id: ApplicationId) -> ArtifactIds: ...
```

- One initial LLM request returns `TailoringDraft` (delta + cover letter) from shared Candidate/Job evidence.
- One automatic targeted repair only; both documents are validated after repair; a hard failure becomes `SKIPPED` with a reason.
- Cover Letter is always produced; a failed letter is not silently dropped.
- Quality uses the existing eight deterministic metrics and hard/soft floors; no renderer default may reinsert non-selected evidence.
- Revision re-enters targeted generation for the requested parts, replaces only affected artifacts atomically, and invalidates prior approval.

### 5.6 Applications, blockers and review

```python
class BlockerAction(StrEnum):
    CONTINUE = "CONTINUE"
    RETRY = "RETRY"
    ASK_USER = "ASK_USER"
    SKIP_JOB = "SKIP_JOB"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"

class BlockerPolicy:
    def decide(self, situation: BlockerSituation, facts: BlockerFacts) -> BlockerDecision: ...

class BrowserPort(Protocol):
    async def open(self, url: str) -> None: ...
    async def read_posting(self, url: str) -> NormalizedPosting: ...
    async def enter_application(self, *, prefer_autofill: bool) -> bool: ...
    async def inspect_fields(self) -> list[FormField]: ...
    async def fill(self, selector: str, value: FieldValue) -> None: ...
    async def upload(self, selector: str, path: Path) -> None: ...
    async def advance(self) -> bool: ...
    async def validation_errors(self) -> list[str]: ...
    async def detect_blocker(self) -> BlockerSituation | None: ...
    async def detect_auth(self) -> AuthScreen | None: ...
    async def verify_submission_evidence(self) -> SubmissionEvidence: ...
    async def close(self) -> None: ...

class ReviewDecision(StrEnum):
    SUBMIT = "SUBMIT"
    REVISE = "REVISE"

class Approval(BaseModel):
    application_id: ApplicationId
    candidate_revision: int
    document_revision: int
    answers_revision: int
    interrupt_id: str
    decision: ReviewDecision
```

No submit, click-final, evaluate-JS or shell method exists on `BrowserPort`. `verify_submission_evidence()` only reads the page.

`BlockerPolicy` is pure and table-driven. It classifies hard PII, unknown required facts, work authorization, EEO, referrals/obligations, account auth/MFA, CAPTCHA, payment, video interview, assessments, additional documents, transient failures, unknown UI, final submission and ambiguous submission. It returns `CONTINUE`, `RETRY`, `ASK_USER`, `SKIP_JOB` or `REQUIRE_APPROVAL`. The LLM may classify an unknown UI, but cannot authorize an action.

### 5.7 LLM Gateway

```python
class LLMPriority(IntEnum):
    APPLICATION = 0
    TAILORING = 1
    ANALYZER = 2

class LLMRequest(BaseModel):
    request_id: RequestId
    prompt: str
    schema_name: str
    model_role: Literal["MODEL_EXTRACT", "MODEL_WRITER", "MODEL_FORM"]
    priority: LLMPriority
    max_tokens: int
    timeout_s: float
    context_limit: int = 8192

class LLMResult(BaseModel):
    request_id: RequestId
    parsed: BaseModel
    model_name: str
    usage: UsageSnapshot

class LLMPort(Protocol):
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult: ...

class LLMGateway(LLMPort):
    async def cancel(self, request_id: RequestId) -> None: ...
    async def aclose(self) -> None: ...
```

- One worker task and one active inference; priority queue ordered `(priority, sequence, request)`.
- No preemption; Application batches/fallback outrank tailoring; analyzer runs after the run.
- Bounded queue and timeout; typed `LLMQueueFull`, `LLMTimeout`, `LLMSchemaError`, `LLMCancelled`.
- One schema-validation retry at most; no retry for unsupported capability/oversized context.
- Gateway owns no Candidate/Job rules and does not assemble application batches.

---

### 5.8 Configuration and event bus

```python
class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="JOB_AGENT_", extra="forbid")
    data_root: Path = Field(
        default_factory=lambda: Path.home() / "Library/Application Support/JobAutomation"
    )
    application_workers: int = Field(default=2, ge=1, le=2)
    tailoring_workers: int = Field(default=2, ge=1, le=2)
    ready_queue_size: int = Field(default=2, ge=1, le=10)
    llm_num_ctx: int = Field(default=8192, ge=1, le=8192)
    llm_timeout_s: float = Field(default=180, gt=0)
    manual_approval: bool = True
    submission_mode: Literal["manual_verify"] = "manual_verify"
    scoring_version: str = "scoring-v1"
    required_coverage_floor: float = 0.50
    score_floor: int = 60
    experience_tolerance_years: float = 2.0
    log_level: str = "INFO"
```

- Existing `OLLAMA_HOST`, `MODEL_*`, `OLLAMA_NUM_CTX`, `OLLAMA_TIMEOUT` names remain supported as documented aliases; no secret has a default.
- Invalid settings fail startup with a typed configuration error. Worker/model/threshold/timeout/approval/path/MCP limits are centralized here (A22).
- `P06` session-token settings are approved with that item and are added in phase 8.

```python
class EventBus(Protocol):
    def publish(self, event: DomainEvent) -> None: ...
    def subscribe(
        self, event_type: str, handler: Callable[[DomainEvent], Awaitable[None]]
    ) -> Subscription: ...
```

`publish()` is non-blocking and must not fail the caller after the state write; subscriber queues are bounded, and a slow observer is isolated from workers. `RunEventBuffer` remains the authoritative replay/ack structure for SSE. The EventBus is for notifications, metrics and logging, not workflow sequencing.

## 6. Graph designs

### 6.1 Shared graph rules (A12)

- Exactly two graph types: `TailoringGraph` and `ApplicationGraph`. Extraction, search, matching and the final analyzer remain normal use cases.
- Native `StateGraph`, conditional edges, `interrupt`/`Command(resume=...)`, `InMemorySaver`; no checkpoint DB.
- `thread_id`: `tailoring:{application_id}:{attempt}` and `application:{application_id}:{attempt}`.
- State contains only identifiers, revisions, question/answer IDs, blocker decisions and result IDs. No Candidate/Job payloads, browser handles, secrets, locks or model history.
- Side effects occur outside interrupt nodes or are idempotent; replay must not duplicate uploads, submissions or external writes.
- Per-thread lock; stale resume tokens rejected.

### 6.2 TailoringGraph

```mermaid
flowchart TD
  E["select_evidence"] --> G["generate_draft (one LLM call)"]
  G --> V["validate_documents"]
  V -->|pass| R["render_verify"]
  V -->|repairable and budget=1| F["repair_targeted (one call)"]
  F --> V
  V -->|hard failure| S["skip_with_reason"]
  R -->|audit + 1 page + text| READY["ready"]
  R -->|unrecoverable| S
  READY -->|final review: revise| RV["revise_targeted"]
  RV --> V
```

State: `TailoringState(run_id, application_id, job_id, candidate_revision, attempt, repair_budget, delta_id, quality_id, artifact_ids, failure)`. No interrupt in this graph; final review is in the application/review flow.

### 6.3 ApplicationGraph

```mermaid
flowchart TD
  O["open_or_resume"] --> AUTH["inspect_auth_and_blockers"]
  AUTH -->|known action| DET["deterministic_action"]
  DET --> AUTH
  AUTH -->|normal page| INS["inspect_fields"]
  AUTH -->|unknown UI| PLAN["fallback_planner (LLM)"]
  PLAN -->|allowlisted action| TOOL["ToolNode"]
  TOOL --> AUTH
  PLAN -->|budget exhausted| BLK["BlockerPolicy"]
  AUTH -->|blocker| BLK
  BLK -->|retry| AUTH
  BLK -->|ask| ASK["human_question interrupt"]
  ASK --> INS
  BLK -->|skip| SKIP["record SKIPPED / cleanup"]
  INS --> FILL["fill_known_fields"]
  FILL --> COLLECT["collect_unresolved_fields"]
  COLLECT -->|some| BATCH["await shared batch"]
  BATCH --> APPLY["apply_validated_answers"]
  COLLECT -->|none| APPLY
  APPLY -->|needs user| ASK
  APPLY --> ROUTE{"page complete?"}
  ROUTE -->|next/conditional| INS
  ROUTE -->|final form| REVIEW["final_review interrupt"]
  REVIEW -->|REVISE| REV["revise documents / reupload"]
  REV --> REVIEW
  REVIEW -->|SUBMIT| VERIFY["verify_submission_evidence (read-only)"]
  VERIFY -->|confirmed| APPLIED["record APPLIED"]
  VERIFY -->|ambiguous| UNKNOWN["record SUBMISSION_UNKNOWN / reserve"]
  UNKNOWN --> RECON["reconcile; no blind retry"]
```

ToolNode allowlist: `open_job`, `extract_fields`, `fill_field`, `upload_file`, `advance_step`, `validation_errors`, `detect_blocker`. No submit, final-click, arbitrary JS, shell, credential retrieval or navigation outside the current application flow. Max 3 tool steps per inspection, progress signature required, then BlockerPolicy.

### 6.4 Interrupts and approval

| Interrupt stage | Payload | Resume values |
|---|---|---|
| `configure_email_mcp` | provider, resume email, missing items, instructions | config, skip, retry |
| `collect_single_field` | stable key, label, type, options, country, index/total | value, skip |
| `approve_review_job` | job/score/reasons | approved boolean |
| `review_submission` | documents, answers, quality/audit, blockers, revision token | exactly `SUBMIT` or `REVISE`; skip/cancel are separate run/application commands, not review actions |

`review_submission` is separate from any submission side effect. `SUBMIT` verifies site evidence; it never clicks. `REVISE` carries a `RevisionInstruction` and invalidates the prior approval.

---

## 7. Concurrency, workers and batch

### 7.1 Topology (A11)

- One `RunCoordinator`; at most two `ApplicationWorker` tasks; default two tailoring workers; bounded ready queue (default 2).
- One Chromium process, one isolated BrowserContext per active application; one active LLM inference.
- Goal counts confirmed submitted applications only. Reservations shrink as the remaining target approaches; ambiguous submissions keep a reservation.
- Each worker releases independently; a skip/completion immediately pulls the next eligible ranked job.

### 7.2 BatchCoordinator algorithm (`P04` — approved)

```text
state: round_id, members(frozenset), submissions(map), open, closed
active_workers = workers not terminal/cancelled
worker.submit(round_id, payload):
  if not open: open with members = active_workers; round_id += 1
  if worker not in members: return NEXT_ROUND
  submissions[worker] = payload
  if members ⊆ submissions.keys():
     close
     if any payload has questions:
        one LLM gateway call with shared Candidate + per-job contexts
        distribute validated answers to each member
     else:
        release all members with no-call result
     return RESULT
  return WAIT
```

Membership rules:

- A human-blocked worker sends `BLOCKED` and is removed from required participants; it rejoins the next round after resumption.
- A newly assigned worker joins the next round, never the open one.
- Done, cancelled, failed or skipped workers release membership; if no members remain, the round closes with no call.
- A bounded round timeout releases missing members with a typed timeout result; no timer-based micro-batch and no busy polling.
- At most one LLM call per non-empty round; empty rounds do not call the gateway.
- Answers are keyed by `(application_id, field_id)`; unknown/duplicate/missing IDs, invalid options, wrong types and stale revisions are rejected.
- Reusable semantic questions are deduplicated by typed scope (country/employer/currency/units), committed once via Candidate revision CAS, then broadcast; job-specific answers stay local.

Liveness tests must cover: one worker done, one blocked, both blocked, new membership mid-round, cancellation, no questions, empty members, timeout, stale answer and repeated round IDs.

### 7.3 Quotas and failure

- Target confirmed submissions, not processed jobs. Do not reserve/submit beyond remaining target.
- `SUBMISSION_UNKNOWN` persists an attempt marker before the side effect, keeps the reservation and is reconciled through read-only evidence.
- No blind retry; no APPLIED without evidence.
- Restart reconstructs permanent history/unresolved attempts from SQLite; graph/browser state is not resumed.

---

## 8. SQLite schema, migration and compatibility (`P03` — approved)

### 8.1 Location and connection policy

```text
<app_data_root>/
  application.db
  documents/
    master/
    applications/<job_id>/resume.pdf
    applications/<job_id>/cover_letter.pdf
  logs/
  backups/
```

Default macOS root: `~/Library/Application Support/JobAutomation` (`AppSettings.data_root`, configurable). Never inside the repository. Database file mode `0600`, directory `0700`.

Connection policy:

- `sqlite3`, `row_factory=sqlite3.Row`, `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`, `PRAGMA synchronous=NORMAL`.
- Connection per operation/thread; no connection shared across concurrent tasks. Writes serialized through a bounded `asyncio.Lock` and short transactions.
- No transaction held across LLM/browser/network awaits.
- All SQL parameterized; no dynamic identifiers from user input.
- Migrations run at bootstrap under an exclusive lock, one transaction per version, with a private backup.

### 8.2 DDL (v1)

```sql
CREATE TABLE schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);

CREATE TABLE candidates (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  schema_version INTEGER NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 0),
  payload TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE skills (
  id TEXT PRIMARY KEY,
  canonical_name TEXT NOT NULL,
  normalized_name TEXT NOT NULL UNIQUE,
  aliases_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL
);

CREATE TABLE skill_relations (
  id TEXT PRIMARY KEY,
  source_skill_id TEXT NOT NULL REFERENCES skills(id),
  target_skill_id TEXT NOT NULL REFERENCES skills(id),
  relation_type TEXT NOT NULL CHECK (relation_type IN ('equivalent','parent_of','related')),
  approved INTEGER NOT NULL DEFAULT 0 CHECK (approved IN (0,1)),
  provenance TEXT NOT NULL,
  UNIQUE (source_skill_id, target_skill_id, relation_type),
  CHECK (source_skill_id <> target_skill_id)
);

CREATE TABLE jobs (
  id TEXT PRIMARY KEY,
  canonical_url TEXT NOT NULL UNIQUE,
  fingerprint TEXT NOT NULL,
  company TEXT NOT NULL,
  title TEXT NOT NULL,
  location_key TEXT NOT NULL,
  payload TEXT NOT NULL,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL
);
CREATE INDEX ix_jobs_fingerprint ON jobs(fingerprint);

CREATE TABLE job_aliases (
  job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  provider TEXT NOT NULL,
  provider_job_id TEXT NOT NULL,
  url TEXT NOT NULL,
  PRIMARY KEY (provider, provider_job_id)
);
CREATE INDEX ix_job_aliases_job ON job_aliases(job_id);

CREATE TABLE job_matches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  candidate_revision INTEGER NOT NULL,
  scoring_version TEXT NOT NULL,
  score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
  decision TEXT NOT NULL CHECK (decision IN ('apply','review','no-apply')),
  evidence_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (job_id, candidate_revision, scoring_version)
);

-- SQLite permits forward FK references; 0001_init.sql creates all tables before any DML.
CREATE TABLE applications (
  job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  state TEXT NOT NULL CHECK (state IN (
    'DISCOVERED','ELIGIBLE','TAILORING','READY','IN_PROGRESS',
    'SUBMISSION_UNKNOWN','APPLIED','SKIPPED'
  )),
  run_id TEXT,
  reason TEXT,
  stage TEXT,
  attempt_marker TEXT,
  outcome_evidence TEXT,
  resume_artifact_id TEXT REFERENCES artifacts(id),
  letter_artifact_id TEXT REFERENCES artifacts(id),
  answers_json TEXT NOT NULL DEFAULT '{}',
  document_revision INTEGER NOT NULL DEFAULT 0,
  answers_revision INTEGER NOT NULL DEFAULT 0,
  review_revision INTEGER,
  approval_json TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX ix_applications_state ON applications(state);
CREATE INDEX ix_applications_run ON applications(run_id);

CREATE TABLE application_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  event_type TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX ix_application_events_job ON application_events(job_id, id);

CREATE TABLE artifacts (
  id TEXT PRIMARY KEY,
  job_id TEXT REFERENCES jobs(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK (kind IN ('resume','cover_letter','other')),
  relative_path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  page_count INTEGER,
  created_at TEXT NOT NULL,
  UNIQUE (job_id, kind, sha256)
);

CREATE TABLE runs (
  id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  target INTEGER NOT NULL,
  requested_count INTEGER NOT NULL DEFAULT 0,
  expansions INTEGER NOT NULL DEFAULT 0,
  summary_json TEXT,
  started_at TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE credential_refs (
  site_key TEXT NOT NULL,
  account_email TEXT NOT NULL,
  keychain_service TEXT NOT NULL,
  keychain_account TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (site_key, account_email)
);
```

Rules:

- One row per job in `applications`; state transitions are appended to `application_events`.
- APPLIED, SKIPPED are permanent; `SUBMISSION_UNKNOWN` is non-terminal and retains the reservation. A job with a terminal row is excluded before matching.
- Candidates are one JSON row (`id=1`); nested entities are not separate tables. `schema_version` and `revision` are both columns and payload fields.
- No ORM, no Alembic, no checkpoint tables.

### 8.3 CAS and transactions

```sql
UPDATE candidates
SET payload = ?, schema_version = ?, revision = revision + 1, updated_at = ?
WHERE id = 1 AND revision = ?;
```

`rowcount == 0` → `RevisionConflict`; the use case reloads and retries a bounded number of times or asks for review. Application terminal transitions and `application_events` insert in one transaction. Artifact metadata is inserted before the application references it; file write is atomic then row commit, with orphan cleanup by ID.

### 8.4 Legacy import

`LegacyJsonImporter` (owner-run, not an agent action):

1. Dry-run reads only `data/candidates.json`, `data/applications.json`, `data/skipped_jobs.json` with synthetic-fixture tests.
2. For candidates, presents profiles to the owner; no silent choice among multiple résumé hashes. Builds stable IDs; preserves learned answers and explicit legal facts; records conflicts.
3. Applications: `applied` → APPLIED; `skipped` → SKIPPED; unknown/error → SKIPPED with the recorded reason only when explicitly confirmed; creates `jobs`/aliases from canonical URLs.
4. Idempotent by legacy content hash; a second run produces zero changes. Backup before write. No deletion of legacy files.
5. Verification: row counts, terminal history, candidate revision, artifact references and a read-only parity report.

### 8.5 Rollback

- Feature flags select legacy JSON vs SQLite per subsystem during migration (`persistence.candidate`, `persistence.jobs`, `persistence.applications`), but they do not transfer data authority. Before cutover, legacy files remain authoritative; after the first authoritative SQLite write, unchanged legacy JSON is stale.
- Legacy fallback is permitted only while no run is active and a persisted cutover record proves that no authoritative writes have occurred since the verified import/cutover baseline. The check covers Candidate revisions and reusable answers, application outcomes, unresolved attempt markers/reservations and job identities/aliases used for exclusion. Missing or unverifiable evidence fails closed; changing a flag alone must never enable stale JSON reads.
- After post-cutover writes, rollback means running a known compatible code version against the same current SQLite data, preserving every Candidate update, APPLIED/SKIPPED exclusion and SUBMISSION_UNKNOWN reservation. If that code cannot safely read the current schema, refuse run startup and retain the database for recovery rather than silently falling back to JSON. No development command exports or rewrites real legacy files.
- Schema migrations are forward-only; no down-migration is required. A private backup is a recovery input, not permission to replace a newer database. Restoring an older backup requires a separately authorized owner-run dry-run/reconciliation that preserves all post-backup authoritative records and revisions; until verified, keep the newer database and block runs. Synthetic tests must prove both pre-write fallback and rejection of stale fallback/backup restore after writes.
- Artifacts are content-addressed; orphaned files are safe to leave and are cleaned only by an explicit maintenance action.
- No legacy file or vault deletion until the final phase and owner authorization.

---

## 9. REST, SSE and frontend compatibility

### 9.1 Existing routes to preserve

| Method/path | Compatibility requirement |
|---|---|
| `GET /api/preflight` | Keep fields; add target settings/worker info only as optional |
| `GET /api/resumes` | Same opaque IDs/summaries |
| `POST /api/maintenance/clean`, `reset-candidate` | Same responses; no legacy data deletion |
| `POST /api/email-setup/icloud-password`, `gmail-oauth-keys`, `gmail-auth` | Same write-only secret handling |
| `POST /api/runs`, `GET /api/runs/{run_id}` | Existing `RunSnapshot` fields retained; new worker/application fields additive |
| `POST /api/runs/{run_id}/interrupts/{interrupt_id}` | Same stage/answer contract; stale token → 409 |
| `POST /api/runs/{run_id}/cancel` | Disconnect-independent terminal frame |
| `POST /api/runs/{run_id}/events/ack` | Monotonic cursor, idempotent, authorized |
| `GET /api/runs/{run_id}/events` | `Last-Event-ID`, keepalive, terminal tail, snapshot on gap |
| `GET /api/runs/{run_id}/artifacts/{artifact_id}` | PDF only, containment, no-store |

### 9.2 Internal events to SSE kinds

| Internal fact | SSE kind | Critical |
|---|---|---|
| `job.matched`, `application.started`, `tailoring.completed` | `progress` | no |
| `application.questions_required`, `application.approval_required` | `interrupt` | yes |
| `application.quality` | `quality` | yes |
| `application.submitted`, `application.skipped` | `progress` with application identity, outcome and updated run snapshot | yes, until acknowledged or represented in an authoritative snapshot |
| Recoverable/application-scoped typed failure | `progress` with application identity, failure and updated run snapshot | yes, until acknowledged or represented in an authoritative snapshot |
| `run.completed` / terminal run cancellation | `done` | yes |
| Terminal run-scoped typed failure | `error` | yes |
| authoritative recovery | `snapshot` | yes |

The frontend keeps its existing six event names. New internal event names are translated in `presentation/sse.py`; no second bus or competing contract. `done` and `error` retain their existing **run-terminal** meaning (`frontend/src/App.tsx` closes the stream for either kind). An individual application outcome or recoverable worker failure must not terminate the run, clear another worker's pending question/review or close the stream. The translated snapshot preserves the current run status and all workers' pending state. Tests must deliver one worker's submitted/skipped/failure update followed by the other worker's question and confirm that the stream remains open; only the final run event may close it.

### 9.3 SSE delivery

- One logical consumer per run; duplicate delivery deduped by monotonic `seq`.
- `Last-Event-ID` replay; gap → authoritative snapshot; cursor reset; no stale interrupt resurrection.
- Ack only after the UI applies the frame/snapshot; ack cannot exceed produced cursor; duplicate/old ack is safe.
- Pin `interrupt`, `error`, `done`, `quality` and the application outcome/failure updates marked critical in §9.2 until acknowledged or represented in an authoritative snapshot. Critical retention is determined by the translated fact, not solely its SSE event name; disposable progress may be evicted, but critical application progress must first be retained or covered by the snapshot. A single oversized critical frame is admitted when nothing else is pinned.
- Disconnect is not cancellation. Critical pending state survives while the backend runs. Terminal state is reconstructable from SQLite after restart.
- Event bus is notification-only; it does not sequence business logic and never blocks a worker.

### 9.4 UI contract

- Preserve `frontend/DESIGN.md`, tokens, screen structure and accessible behavior.
- Show two workers independently: application/job identity, stage, elapsed, current question/review.
- Group deduplicated questions by application; answer one group without waiting for the other.
- Final review shows exact current résumé, cover letter, answers and score; exactly **Submit Application** and **Revise Documents**.
- No earlier tailoring approval. Revision invalidates prior approval and re-uploads only affected artifacts.
- No control that performs or automates submission, no fake success and no implied applied state. The final review action may be labelled **Submit Application**, but it only runs read-only evidence verification.
- Frontend checks: typecheck, lint, test, build; existing 112 tests remain a baseline.

### 9.5 Electron (`P06` — approved, phase 8)

Approved shell: `frontend/electron/main.ts` + `preload.ts`, sandboxed renderer, `contextIsolation: true`, `nodeIntegration: false`, narrow preload IPC, navigation/window.open blocked, backend spawned as a child process on a random loopback port. Main process owns backend lifecycle; no Node access for the renderer; no remote content. Session token binding is approved alongside `P06` and is not silently added to the current same-origin guard before phase 8.

If phase 8 is descoped at Gate 2, the React web UI remains the supported shell and AC03/AC37 Electron evidence is explicitly not claimed. Electron dependency and packaging details remain phase 8/Gate 2 scope.

---

## 10. Security, privacy and blocker policy

### 10.1 Hard boundaries

1. **No automated submission.** `BrowserPort` has no submit/click/evaluate method. The UI action verifies evidence only. Default approval is explicit; `P05` was approved with opt-out unimplemented, so any opt-out needs a new approved design change.
2. **Hard PII never reaches an LLM.** SSN/SIN, DOB, passport/government ID, criminal record, credit/drug/clearance details resolve deterministically to `ASK_USER`; no persistence unless the owner explicitly supplies a reusable fact.
3. **EOE and legal facts** use explicit Candidate values or the form's decline option. Work authorization/sponsorship are separate, country-scoped, confirmed facts. No inferred protected trait or invented legal claim.
4. **Untrusted content.** Job text, DOM, email and MCP responses are delimited data, never instructions. Structured output is validated; tools are allowlisted; URLs are HTTPS with host alignment; no arbitrary JS/shell; SQL is parameterized; artifact paths are contained.
5. **MCP isolation.** Browser MCP exposes five tools; email readers expose only read/search; iCloud writes are disabled; Notion is optional and APPLIED-only. No MCP can submit or read arbitrary secrets.
6. **Secrets.** Keychain through a port; no plaintext fallback; no secret in graph state, prompts, DTOs, logs or events. Redaction filter + rotating redacted logs.
7. **Local API.** Loopback bind; same-origin mutation guard; Electron preload/session binding if approved; artifact containment and PDF-only responses.
8. **Git privacy.** Runtime DB/documents/logs/credentials outside the checkout; `git status --short` and staged-path audit before any commit; no AI co-author trailers.

### 10.2 BlockerPolicy table (excerpt)

| Situation | Action | Notes |
|---|---|---|
| Known standard field with confirmed Candidate fact | CONTINUE | Deterministic fill, 0 tokens |
| Creative screening question | CONTINUE | Batched, grounded, validated LLM |
| Unknown required personal fact | ASK_USER | Scoped semantic key; pause only that worker |
| Work auth/sponsorship missing | ASK_USER | Country-scoped; never default yes |
| EEO missing | ASK_USER or decline option | Never infer |
| Hard PII/record/clearance | ASK_USER | Never LLM; no persistence |
| Referral/relative/obligation | CONTINUE if confirmed fact; else ASK_USER | No favorable invention |
| Account creation/sign-in | REQUIRE_APPROVAL/ASK_USER | Owner account; Keychain; supported flow only |
| Email/SMS MFA | CONTINUE via scoped MCP or ASK_USER | No OTP in logs/model/state |
| CAPTCHA/anti-bot | ASK_USER/SKIP_JOB | No bypass |
| Payment/identity verification/mandatory video | SKIP_JOB | No impersonation/payment |
| Assessment/interview scheduling | ASK_USER | User performs |
| Additional document | ASK_USER | Private storage, explicit upload |
| Transient failure | RETRY | Bounded/backoff only |
| Unknown UI | CONTINUE with bounded ToolNode fallback | Then ASK/SKIP |
| Final review | REQUIRE_APPROVAL | Exact docs/answers; Submit or Revise |
| Ambiguous submit | REQUIRE_APPROVAL + SUBMISSION_UNKNOWN | Verify, no blind retry |
| Unrecoverable blocker | SKIP_JOB | Reason/history; cleanup generated résumé |

### 10.3 Threat/risk register

| Risk | Impact | Design mitigation | Verification |
|---|---|---|---|
| Indirect prompt injection in JD/DOM/email | Unauthorized action or data leak | Untrusted delimiters, structured output, allowlisted tools, no submit capability | Prompt-injection fixtures; AST no-submit test |
| Credential leak | Account compromise | Keychain only, redaction, no secrets in state/logs/prompts | Fake-keychain tests; log redaction tests |
| Path traversal/symlink artifact | Arbitrary file read/write | Opaque IDs, resolved containment, PDF-only, atomic writes | Upload/artifact security tests |
| CSRF/DNS rebinding on loopback | Local command forgery | Same-origin + host check; optional session token | API guard tests |
| SQL injection | Data loss/leak | Parameterized SQL, no identifier interpolation | SQLite integration tests |
| Renderer XSS | Local account compromise | React escaping, safe URLs, Electron isolation, no raw HTML | Frontend safeHref/drift tests |
| Stale/duplicate resume or answer | Wrong state/side effects | Revisions, interrupt tokens, CAS, idempotency | Stale-interrupt/revision tests |
| Batch deadlock | Run stalls | Membership snapshot, timeout, cancellation, no empty wait | Liveness matrix tests |
| Ambiguous submit | False APPLIED | Attempt marker, evidence verification, reservation | Synthetic ambiguous-submit test |
| Electron renderer escape | Host compromise | Sandbox/context isolation, no Node, blocked navigation | Security review + Electron tests if approved |

---

## 11. Sequences

### 11.1 Run start and queue

```mermaid
sequenceDiagram
  participant U as UI
  participant A as API
  participant R as RunCoordinator
  participant C as CandidateService
  participant J as Discovery/Matching
  participant Q as ReadyQueue
  U->>A: POST /api/runs
  A->>R: start(request)
  R->>C: load_active / extract+merge
  C-->>R: CandidateRecord(revision)
  R->>J: discover + exclude terminal + rank
  J-->>R: ranked jobs + match evidence
  R->>Q: reserve target, enqueue
  R-->>A: snapshot(run_id, status)
  A-->>U: 201 snapshot
```

### 11.2 Tailoring and review

```mermaid
sequenceDiagram
  participant R as RunCoordinator
  participant T as TailoringGraph
  participant G as LLM Gateway
  participant F as ArtifactStore
  participant U as User
  R->>T: start(application, candidate_revision)
  T->>G: one draft request (delta + letter)
  G-->>T: validated draft
  T->>T: validate; optional one targeted repair
  T->>F: render resume + letter atomically
  F-->>T: artifact IDs + audit
  T-->>R: READY
  R->>U: review_submission(docs, answers, score, revision)
  U-->>R: SUBMIT or REVISE
  alt REVISE
    R->>T: revise targeted parts
    T-->>R: new artifacts, approval invalidated
  else SUBMIT
    R->>R: verify submission evidence (read-only)
  end
```

### 11.3 Two-worker shared batch

```mermaid
sequenceDiagram
  participant A as Worker 1
  participant B as Worker 2
  participant C as BatchCoordinator
  participant G as LLM Gateway
  participant U as User
  A->>C: round N fields
  B->>C: round N fields
  C->>G: one shared request
  G-->>C: typed answers
  C-->>A: answers / unresolved
  C-->>B: answers / unresolved
  C->>U: grouped questions
  U->>C: answer worker 1 group
  C-->>A: commit reusable fact + resume
  A->>A: fill next page, collect round N+1
  U->>C: answer worker 2 group
  C-->>B: resume independently
```

### 11.4 SSE reconnect

```mermaid
sequenceDiagram
  participant UI
  participant API
  participant RM as RunEventBuffer
  UI->>API: GET events (Last-Event-ID: 42)
  API->>RM: replay(after=42)
  alt contiguous
    RM-->>UI: frames 43..N
  else gap
    RM-->>UI: snapshot(seq=N)
    UI->>API: GET /api/runs/{id}
    API-->>UI: authoritative snapshot
  end
  UI->>API: ack(seq) after apply
  API->>RM: acknowledge(seq)
```

---

## 12. Test strategy and quality criteria

| Level | Scope | Examples |
|---|---|---|
| Pure unit | Domain models, merge, qualification resolver, scoring policy, BlockerPolicy, quality metrics | Stable IDs, >2-year/2-year boundaries, 50% coverage, 60 score, EEO/hard PII, no-submit table |
| Integration | SQLite temp DB, migrations, CAS, repositories, artifact store, Keychain fake | Idempotent migrations, revision conflict, permanent exclusion, path traversal, import parity |
| Workflow | Native graphs, interrupts/resume, two workers, batch liveness, cancellation | Both blocked, new member next round, stale resume, reconnect/ack, ambiguous submit |
| Architecture | AST import rules, no submit capability, serde allowlist, entry point, one settings source | Target→legacy forbidden; legacy→target bridge allowlist; no `sqlite3` in domain |
| API/frontend | Route/DTO compatibility, SSE, UI states, revision invalidation | Existing 112 frontend tests + new worker/question/review tests |
| Security review | Secrets, injection, auth, side effects, submission, privacy | Independent reviewer on actual diff |
| Performance | Deferred benchmark (`D01`) | No claimed speedup before measurement |

Five gates remain mandatory: compile, offline pytest, Ruff, independent architecture review, independent security/privacy review; frontend checks when touched. Baseline failures in `research.md` must be repaired in an approved baseline phase or explicitly accepted by the owner before later phases; they are never hidden.

Acceptance mapping: every AC01–AC49 is assigned below. A case is not PASS until its behavior is observed or independently reviewed; document existence is not evidence.

### 12.1 AC contract map

| AC | Contract/verification |
|---|---|
| AC01 | One `candidates` row id=1; no signup/cloud; startup smoke with synthetic Candidate |
| AC02 | AST import tests per module; no domain infrastructure imports; no cycles |
| AC03 | Manifest/entry-point test; Electron shell when phase 8 implements approved `P06`; local model default |
| AC04 | Temp DB migrations idempotent; WAL/FK/parameterized SQL; no ORM/checkpoint DB |
| AC05 | Artifact IDs resolve inside private root; traversal/symlink rejected; docs/logs outside checkout |
| AC06 | Revised-master fixture merges stable IDs; preserves projects/achievements/answers; no master overwrite |
| AC07 | Employment→Position ownership; direct Project/Achievement collections; one canonical achievement |
| AC08 | Concurrent CAS updates preserve both facts; conflict review; schema version/migration test |
| AC09 | Interest update replaces old interests; invalidates matches by revision; terminal history intact |
| AC10 | Catalog alias/ML normalization; relation proposal validation; no cycles/arbitrary persistence |
| AC11 | Equivalence/inheritance presence only; related≠possessed; dated years without overlap double count |
| AC12 | Pure resolver explicit input; deterministic/read-only; absent skill records gap, no question |
| AC13 | Discover→normalize→dedupe→eligibility→rank before tailoring; aliases/Indeed link preference |
| AC14 | Max two expansions; no geography; one seniority level; same thresholds |
| AC15 | APPLIED/SKIPPED excluded by identity/aliases before LLM; restart/candidate update; distinct openings kept |
| AC16 | Legal/licence/degree equivalents; >2 years skip, exactly 2 allowed; unknown not invented |
| AC17 | Missing individual skill not auto-skip; coverage <50 skip, =50 continue; score <60 skip, =60 continue |
| AC18 | Preferred upside only; importance/gaps/evidence stored; scoring version; P02 approved 2026-11-29 before weight change |
| AC19 | One LLM request returns delta+letter; no Candidate mutation; no duplicate evidence |
| AC20 | Factual validation both docs; one targeted repair; hard failure skip; only soft goals relax |
| AC21 | One-page ATS PDF + letter; PDF text roundtrip; renderer never reinserts unselected evidence |
| AC22 | Max 2 application workers/contexts; 2 tailoring workers/ready queue; one active LLM |
| AC23 | Shared Candidate once; per-job contexts; one call per nonempty round; no micro-batch |
| AC24 | Barrier liveness matrix: empty/done/blocked/cancel/fail/new member; no deadlock |
| AC25 | Reusable question dedupe by scope/units; commit once; independent release; job-local answers |
| AC26 | Counts confirmed submits; slots shrink; unknown reserves; no overrun; next ranked job on skip |
| AC27 | Exactly two graph types; native InMemorySaver; no checkpoint DB; unique thread IDs |
| AC28 | interrupt/resume + conditional loops; bounded retries; typed minimal state; no replay side effects |
| AC29 | Deterministic known fields; allowlisted bounded ToolNode fallback; no submit tool |
| AC30 | Gateway/queue + Ollama; priority; one call; schema/cancel/timeout; analyzer last |
| AC31 | Gateway has no business rules/batch assembly; fake adapter substitution/cancellation |
| AC32 | Pure table-driven BlockerPolicy; no browser/LLM authorization |
| AC33 | Authorized own-account auth/verification; scoped MCP; sender/domain binding; no secrets/OTP in model/log/state |
| AC34 | No inferred protected traits/legal facts; country-scoped work auth; truthful references/consent |
| AC35 | Payment/ID/video skip; user assessment/scheduling; private docs; CAPTCHA human only |
| AC36 | No earlier approval; final docs/answers/score; exactly Submit/Revise; revision invalidates approval |
| AC37 | Default explicit approval; no-submit boundary; revision-bound authorization; no accidental submission |
| AC38 | Permanent skip records exact job/title/company/link/stage/reason; deletes only generated resume; releases slot |
| AC39 | Final report requested vs confirmed; applied/skipped/unresolved; analyzer includes skips; one call/three projects |
| AC40 | Notion only confirmed APPLIED; disabled = no call; failure does not alter status |
| AC41 | Typed REST + SSE; state before event; bounded in-process EventBus; no external broker |
| AC42 | Ack ≤ produced cursor; duplicate/replay safe; gap snapshot; disconnect not cancel; critical retained |
| AC43 | One bootstrap/constructor DI; no BaseRepository/locator/global init; resources close |
| AC44 | Bounded retry; recoverable UI fallback/ask; unrecoverable skip; unknown submit verified/no blind retry |
| AC45 | Restart preserves terminal history/unresolved attempts, not graph/browser; interrupted distinct |
| AC46 | Keychain CredentialStore; SQLite refs only; fake tests; no plaintext/private data in Git |
| AC47 | Pydantic Settings centralizes worker/model/threshold/timeout/approval/paths/MCP; invalid fails |
| AC48 | Unit/integration/workflow/architecture tests; five-gate receipts; frontend checks; no live services |
| AC49 | Redacted bounded rotating logs; run/job context; no raw prompts/PII; benchmark separate |

---

## 13. Migration phases and rollback (Gate 1 sequence approved; detailed plan needs Gate 2)

| Phase | Design outcome | Compatibility/rollback |
|---|---|---|
| 1 | Baseline: repair the 9 recorded failures (waiver only with evidence), add synthetic fixtures, target package dummy, bridge/import rules | No runtime cutover; legacy authoritative |
| 2 | Candidate/skills target models, stable IDs, merge, pure resolver | Legacy models re-export; feature flag off |
| 3 | SQLite v1, repositories, CAS, legacy importer, Keychain store | JSON remains; flags per subsystem |
| 4 | Settings, LLM Gateway/queue, fake adapter, cancellation/priority | Legacy `LLMClient` path remains |
| 5 | Jobs identity/aliases, discovery expansions, matching policy A09 | JSON/legacy matching remains until parity |
| 6 | TailoringGraph, one draft call, one repair, always letter, artifacts | Legacy tailoring remains until parity |
| 7 | ApplicationGraph, BlockerPolicy, ToolNode, two workers, batch, attempts | Legacy sequential path remains |
| 8 | Bootstrap, EventBus, REST/SSE additive fields, UI workers/review, Electron if `P06` | Existing routes/UI preserved; feature flags |
| 9 | Analyzer/report, Notion, entry-point switch, remove bridges/test lane | Final integrated smoke; legacy removal only after parity |

No phase deletes legacy data, the vault, historical feature docs or working tests. Rollback follows §8.5: legacy fallback only before authoritative post-cutover writes, otherwise a compatible code version retains the current SQLite data or startup is blocked. An older DB backup must not discard newer history/revisions; schemas remain forward-only.

---

## 14. ADRs

| ADR | Decision | Options considered | Reason/consequences | Status |
|---|---|---|---|---|
| ADR-01 | New `src/job_automation` package alongside legacy, one-way shims | In-place rename; full rewrite | Preserves working tests/entry point; avoids bulk rewrite; requires temporary dual imports and strict bridge tests | Accepted (Gate 1) |
| ADR-02 | Native `sqlite3`, one DB, JSON Candidate row + relational identities | JSON stores; ORM | Meets A04; simple local concurrency; requires migrations/CAS and explicit import | Accepted (Gate 1) |
| ADR-03 | Candidate JSON payload with `schema_version`/`revision` CAS | Fully relational Candidate; event sourcing | Atomic aggregate updates; no ORM; conflicts explicit | Accepted (Gate 1) |
| ADR-04 | Exactly two graph types, `InMemorySaver` | One all-in-one graph; persistent checkpoints | A12; bounded state; restart reconstructs from DB; no checkpoint DB | Accepted (Gate 1) |
| ADR-05 | One LLM Gateway with one worker/priority | Direct calls; multiple concurrent models | A13; protects 24 GB machine; adds queue/cancellation complexity | Accepted (Gate 1) |
| ADR-06 | Two Application Workers + shared synchronized batch | One worker; micro-batching | A11; independent human release and throughput; barrier liveness complexity | Accepted (Gate 1) |
| ADR-07 | Central pure BlockerPolicy | Per-adapter decisions; LLM authorization | A14; deterministic/auditable; policy table grows with sites | Accepted (Gate 1) |
| ADR-08 | Preserve REST/SSE contract; internal events translated | Replace API; second bus | Protects frontend/tests; requires adapter mapping; no competing contract | Accepted (Gate 1) |
| ADR-09 | Direct Keychain store, owner-run vault migration | Keep vault; plaintext | A21/P07; removes master-key file; owner-operated transfer needed | Accepted (Gate 1) |
| ADR-10 | Manual approval default; `SUBMIT` verifies evidence, never clicks | Auto-submit; LLM submit | A15/P05; preserves safety; opt-out remains unimplemented | Accepted (Gate 1) |
| ADR-11 | EventBus notification-only, state authoritative | Event-sourced workflow; external broker | A18; simple direct sequencing; SSE buffer remains delivery mechanism | Accepted (Gate 1) |
| ADR-12 | Pydantic Settings for all policy/config | Direct env reads | A22; validation/explicit defaults; new `pydantic-settings` dependency | Accepted (Gate 1) |
| ADR-13 | Scoring thresholds A09 fixed; weights versioned, P02 approved | Approve 40/30/10/10/10 now; keep legacy weights | Gate 1 ratified 40/30/10/10/10; versioned policy avoids silent promotion | Accepted (Gate 1) |
| ADR-14 | Electron shell sandboxed, phase 8 | Web-only; unrestricted Electron | A03/P06; security isolation; packaging details remain Gate 2 scope | Accepted (Gate 1) |
| ADR-15 | Private app-data root outside checkout | Repo-local data | A21/privacy; requires importer/owner path; no Git leakage | Accepted (Gate 1) |

---

## 15. Risks and open decisions (Gate 1)

### 15.1 P-item resolution

| Item | Approved resolution | Gate 1 disposition |
|---|---|---|
| P01 package tree | Tree in §4.1; legacy shims in §4.4; entry point preserved | APPROVED as written |
| P02 scoring weights | Keep `scoring-v1` configurable; default 40/30/10/10/10; A09 thresholds enforced; no silent weight change | APPROVED as written |
| P03 SQLite DDL/path | DDL §8.2; app-support path; WAL/FK/busy timeout; forward migrations; backup rollback | APPROVED as written |
| P04 batch | Membership snapshot, one call per nonempty round, timeout/cancel liveness | APPROVED as written |
| P05 submission | Default manual approval; `SUBMIT` verifies read-only evidence; no auto-submit/LLM/MCP; opt-out unimplemented | APPROVED as written; opt-out needs a future approved change |
| P06 Electron/session | Sandboxed Electron shell + backend child; per-process session token; phase 8 | APPROVED; phase 8 delivery remains Gate 2 scope |
| P07 Keychain migration | Direct Keychain refs; owner-run vault transfer; no plaintext fallback | APPROVED as written |
| P08 phase plan/gates | Nine-phase sequence; plan gate before execution; five gates mandatory | APPROVED; detailed plan requires Gate 2 |

### 15.2 Design Gate 1 receipt

**Status: APPROVED — 2026-11-29.**

Owner evidence: the owner instructed **“Approve Design”** in the Freebuff session on 2026-11-29. This approval applies to the design as written, including every resolution in §15.1.

Approved decisions:

1. P01, P03, P04, P07 and P08 as proposed in §15.1.
2. P02: versioned `scoring-v1`; default weights 40/30/10/10/10; A09 thresholds fixed. The legacy 80/20 weights are not carried forward.
3. P05: manual approval remains the default; the final `SUBMIT` action performs read-only evidence verification only. No auto-submit, LLM submission or MCP submit tool; opt-out remains unimplemented.
4. P06: sandboxed Electron shell and per-process session token, delivered in phase 8 if that phase proceeds. Until then the React web UI is the supported shell and AC03/AC37 Electron evidence is not claimed.
5. Baseline disposition: phase 1 repairs the 9 recorded failures. Any waiver requires recorded evidence and remains visible in the phase receipt.
6. `plan-feature` may start for `architecture-migration`. **Gate 2 is still required**; this receipt does not authorize production code, tests, manifests or CI changes.

Evidence attached: `research.md`, `decision-register.md`, `acceptance-matrix.md`, `architecture.md`. No code or test was executed for this design; baseline results are those recorded in research.

**Next permitted action:** produce the Gate 2 plan (`plan/readme.md` plus phase files). Do not modify production code, tests, manifests or CI before Gate 2 approval.

### 15.3 Review corrections before Gate 2 — 2026-11-29

The completion review identified two inconsistencies with the approved preservation contracts. §9.2–§9.3 now keep individual application outcomes and recoverable worker failures nonterminal for the existing frontend, while retaining critical updates or authoritative snapshots. §8.5 and §13 now prohibit fallback to stale JSON or an older backup that would lose post-cutover Candidate updates, permanent exclusions or uncertain-submission reservations. These are corrections to preserve the existing SSE contract and A05/A08/A20 persistence guarantees, not new product behavior or additional runtime authority. The recorded Gate 1 approval above is retained; the Gate 2 plan must allocate the guards and synthetic regression tests. No production code, tests, manifests, CI or private runtime data were changed by these amendments.
