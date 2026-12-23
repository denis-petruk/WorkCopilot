# Architecture

WorkCopilot is one local Python program. The package is called `job_automation`. Business rules sit in the middle and know nothing about SQL, HTTP, Chrome or models. One LangGraph graph of seven steps runs the work.

## Layers

```mermaid
flowchart TB
    E["entrypoints: local web page, wiring in bootstrap.py"]
    O["orchestration: run_graph, node modules, run_edges"]
    I["infrastructure: NVIDIA, SQLite, Chrome, Greenhouse, PDF, traces"]
    A["application services and ports.py"]
    D["domain: rules in plain Python and Pydantic"]
    E --> O
    E --> I
    O --> A
    I -->|"implements ports"| A
    A --> D
```

- **Domain** holds the rules: matching, field policy, the truth check on documents. It has no I/O.
- **Application** services coordinate the rules. They reach the outside only through `Protocol` classes in each package's `ports.py`.
- **Infrastructure** implements those protocols.
- **Entrypoints** start the program. `bootstrap.py` is the only place that connects concrete adapters, so the whole object graph is readable in one file.

`tests/architecture/` scans imports and fails the build when a rule is broken. LangGraph may be imported only by the graph assembly (`run_graph.py`) and the two node files that stop for a person (`document_nodes.py` and `form_nodes.py`, which import `interrupt` and nothing else). Browser automation is Patchright, never Playwright.

| Package | Owns |
| --- | --- |
| `candidate` | The confirmed profile, reading a résumé, removing personal data |
| `skills` | A catalog of skills and how they relate, and how much experience the profile proves |
| `jobs` | The search plan, duplicates, eligibility and ranking |
| `tailoring` | Choosing evidence, checking the draft against it, rendering the text |
| `forms` | Which field may be answered by whom, and filling the form up to Submit |
| `shared` | Model interfaces, the egress guard, the retry, errors, trace rows |

## The search

The page starts `search_jobs` in `entrypoints/_search.py`. It runs one round of the graph after another until nothing is left, today's limit is reached or the person presses Stop. One lock keeps two searches from overlapping. If NVIDIA or the job boards are still busy after the retry, it waits five minutes once, then ends and says so.

## The graph

`orchestration/run_graph.py` assembles seven steps. Orange steps can call a model. Green steps stop for the person, and they are the only two that do.

```mermaid
flowchart TD
    START([START]) --> search
    search --> match
    search -->|"nothing new"| END([END])
    match -->|"next posting"| match
    match -->|"best first"| write
    match -->|"none fits"| END
    write --> approve
    write -->|"cannot be written truthfully"| record
    approve -->|"try again"| write
    approve -->|"use both"| fill
    approve -->|"skip"| record
    fill --> hand_over
    fill -->|"no usable form"| record
    hand_over --> record
    record -->|"next job"| write
    record -->|"none left"| END
    classDef model fill:#fdebd0,stroke:#a05a00,color:#111
    classDef person fill:#dff2e1,stroke:#2c6e35,color:#111
    class match,write,fill model
    class approve,hand_over person
```

| Step | What it does | Code |
| --- | --- | --- |
| `search` | Reads the boards and drops what was handled before | `posting_nodes.py` |
| `match` | Reads the postings, three at a time: rules each out as early as possible, or ranks it | `posting_nodes.py` |
| `write` | Writes both documents and drops what no fact supports | `document_nodes.py` |
| `approve` | **Stop one:** the person reads both | `document_nodes.py` |
| `fill` | Fills the form and lists what stays empty | `form_nodes.py` |
| `hand_over` | **Stop two:** the person presses Submit in Chrome | `form_nodes.py` |
| `record` | Stores how the job ended and closes its window | `form_nodes.py` |

**Pace.** Every model port shares one clock in `shared/llm_retry.py`: requests start at least 1.6 seconds apart, because NVIDIA allows about 40 a minute. A 429 holds all of them back. An outage or Stop ends the reading at once.

**No step can click Submit.** `hand_over` waits and reads the page. `tests/architecture/test_no_programmed_submit.py` lists every place the code can act on a page control.

**State.** `RunState` in `run_edges.py` carries keys, counters and the last answer. Postings, documents and the open page stay in `run_context.py`. The state lives in memory for one round. After a crash the job starts over, unless it was already at Submit.

**Routing.** Every edge is a small pure function in `run_edges.py`, without LangGraph or model imports.

**Stops.** `approve` and `hand_over` call LangGraph's `interrupt`. The driver puts the question to the person through the `Person` protocol and resumes with the answer.

**Failures.** A step that cannot be done ends that job with a reason, and the search goes on. An outage of the model service ends the round and records nothing against the job.

**Never twice.** A posting is recorded as `SUBMIT_UNCONFIRMED` before the person can click. From then on no crash, error or stop offers it again, and neither does a repost of it.

### Why a graph and not an agent choosing the next step

The order of the work is known, so a model has nothing useful to decide there. A graph gives me two stops that can wait for a person, and routes I can test one by one. It also keeps untrusted text away from control: a job posting can influence a sentence in a draft, not which step comes next. The cost is one more library to know.

## The form

`FormService.fill` in `forms/application/service.py` is a plain loop over the pages of a form. On each page it uploads the documents, types what exact rules answer from the profile, and asks the writer model once for all required questions that code recognises as open (see the field policy in [security.md](security.md)). It never goes past a page with an empty required question: the person gets that page, with a list of what is empty.

## A model request on its way out

Services depend on `LLMPort`, which returns structured answers. `bootstrap.py` wraps the adapter in a fixed order.

```mermaid
flowchart LR
    S["Service"] --> T["Trace: counts and timings only"]
    T --> R["Retry: once, after a wait, when busy"]
    R --> G["EgressGuard: masks identifiers"]
    G --> H["HTTP adapter"]
    H --> N["NVIDIA Build"]
```

The order matters. The guard sits next to the adapter, so every attempt passes through it. Answers are checked against a Pydantic schema before any rule reads them.

A résumé reading is then checked against the résumé (`candidate/domain/grounding.py`). Each value must be supported by the lines of its own entry, else it is left empty. A place and an employment type must be in the entry's header lines, so a duty that mentions remote work or the next entry's city is not borrowed. Other spellings of a stated value pass: accents, case, line wraps, "ON" for Ontario, "BSc" for Bachelor, "Jan 2024" for 2024-01. Prose may reword a few words but not add a number. The check compares words, so it cannot tell that two stated words were joined into a false claim.

Work is kept small as well. A résumé takes one model call per part, side by side, plus at most one retry: for a broken answer, or one request for each entry the answer left out. Category skill lines are read by code. A posting is read once, and the result is cached by its text and prompt version. A version constant beside each prompt, matcher and renderer must change when its behavior does, or old cached results would hide the change.

## Where the main steps live

| Step | Code |
| --- | --- |
| Read contacts and the name, and list unused lines | `candidate/domain/contacts.py` |
| Remove contact details from a résumé | `candidate/domain/identity.py`, `candidate/domain/privacy.py` |
| Build the search from the profile | `jobs/domain/search_plan.py` |
| List boards and fetch descriptions | `infrastructure/search/greenhouse.py` |
| Split a posting and read its requirements | `infrastructure/llm/job_inference.py` |
| Decide eligibility and rank | `jobs/domain/policies.py` |
| Check what the model wrote | `tailoring/domain/truth.py`; the facts it is checked against: `tailoring/domain/evidence.py` |
| Decide who may answer a field | `forms/domain/fill.py`, `forms/domain/profile_answers.py` |
| Mask outgoing requests | `shared/egress.py` |
| Serve the local page | `entrypoints/web.py`, `entrypoints/_web_run.py`, `entrypoints/_owner.py` |

Everything personal lives in a private data folder outside the repository: SQLite in WAL mode, the PDFs, the Chrome profile and the traces. See [security](security.md).
