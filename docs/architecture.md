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
- **Application** services coordinate the rules. They reach the outside only through `Protocol` classes in `ports.py`.
- **Infrastructure** implements those protocols.
- **Entrypoints** start the program. `bootstrap.py` is the only place that connects concrete adapters, so the whole object graph is readable in one file.

`tests/architecture/` scans imports and fails the build when a rule is broken. LangGraph may be imported only by the graph assembly (`run_graph.py`) and the two node files that stop for a person (`document_nodes.py` and `form_nodes.py`, which import `interrupt` and nothing else). Browser automation is Patchright, never Playwright.

| Package | Owns |
| --- | --- |
| `candidate` | The confirmed profile, reading a résumé, removing personal data |
| `jobs` | The search plan, duplicates, eligibility and ranking |
| `tailoring` | Choosing evidence, checking the draft against it, rendering the text |
| `forms` | Which field may be answered by whom, and filling the form up to Submit |
| `shared` | Model interfaces, the egress guard, the retry, errors, trace rows |

## The search

The page starts `search_jobs` in `entrypoints/_search.py`. It runs one round of the graph after another until nothing is left, today's limit is reached or the person presses Stop. One lock keeps two searches from overlapping. If NVIDIA or the job boards are still busy after the retry, it waits five minutes once, then ends and says so.

## The graph

`orchestration/run_graph.py` assembles seven steps. Orange steps can call a model. Green steps stop for the person, and they are the only two that do. Two switches on the page can answer them instead.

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
| `match` | Reads the postings, eight at a time: rules each out as early as possible, or ranks it. After 30 seconds the best one so far goes on, and the next round reads the rest | `posting_nodes.py` |
| `write` | Writes both documents and drops what no fact supports | `document_nodes.py` |
| `approve` | **Stop one:** the person reads both | `document_nodes.py` |
| `fill` | Fills the form in a Chrome without a window and lists what stays empty | `form_nodes.py` |
| `hand_over` | **Stop two:** the form opens in a window and the person presses Submit, or auto submit does it without one | `form_nodes.py` |
| `record` | Stores how the job ended and closes its window | `form_nodes.py` |

**Pace.** Every model port shares one clock in `shared/llm_retry.py`: requests start at least 1.6 seconds apart, because NVIDIA allows about 40 a minute. A 429 holds all of them back. An outage or Stop ends the reading at once.

**Submit is clicked in one place.** `RunContext.submit` does it once, only when the person turned auto submit on (`Switches` in `_web_run.py`). An empty field, an assumed answer, a CAPTCHA or a missing confirmation goes to the person. Without the switch `hand_over` only waits and reads the page. `tests/architecture/test_no_programmed_submit.py` lists every place the code can act on a page control.

**State.** `RunState` in `run_edges.py` carries keys, counters and the last answer. Postings, documents and the open page stay in `run_context.py`. The state lives in memory for one round. After a crash the job starts over, unless it was already at Submit.

**Routing.** Every edge is a one-line condition in `run_graph.py`, so the file reads like the picture above.

**Stops.** `approve` and `hand_over` call LangGraph's `interrupt`. The driver puts the question to the person through the `Person` protocol and resumes with the answer.

**Failures.** A step that cannot be done ends that job with a reason, and the search goes on. `_step` in `run_graph.py` does this in one place. An outage of the model service ends the round and records nothing against the job.

**Never twice.** A posting is recorded as `SUBMIT_UNCONFIRMED` before anyone can click. From then on no crash, error or stop offers it again, and neither does a repost of it.

### Why a graph and not an agent choosing the next step

The order of the work is known, so a model has nothing useful to decide there. A graph gives me two stops that can wait for a person, and routes I can test one by one. It also keeps untrusted text away from control: a job posting can influence a sentence in a draft, not which step comes next. The cost is one more library to know.

## The form

`FormService.fill` in `forms/application/service.py` fills one page, because a Greenhouse form has one. It uploads the documents, types what exact rules answer from the profile, and asks the writer model once for the required questions that are left and that a model may answer (see the field policy in [security.md](security.md)). What stays empty is listed for the person.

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

A résumé reading is then checked against the résumé (`candidate/domain/extraction.py`). A value whose words are not in the text is left empty. The check compares words, so it cannot tell that two stated words were joined into a false claim.

Work is kept small as well. A résumé takes one request, and one more when the answer is broken. A posting takes one request, which says what the job asks for and which words of the profile show each skill. Code then drops every line that is not in the posting and every proof that is not in the profile. A version constant beside each prompt must change when its behavior does, so that skipped jobs are looked at again.

## Where the main steps live

| Step | Code |
| --- | --- |
| Sort résumé lines into sent and kept | `candidate/domain/contact_block.py` |
| Remove contact details from a résumé | `candidate/domain/identity.py`, `candidate/domain/privacy.py` |
| Build the search from the profile | `jobs/domain/search_plan.py` |
| List boards and fetch descriptions | `infrastructure/search/greenhouse.py` |
| Read a posting and compare it with the profile | `infrastructure/llm/job_reader.py` |
| Decide eligibility and rank | `jobs/application/pipeline.py`, `jobs/domain/policies.py` |
| Check what the model wrote | `tailoring/domain/truth.py`; the facts it is checked against: `tailoring/domain/evidence.py` |
| Decide who may answer a field | `forms/domain/fill.py`, `forms/domain/profile_answers.py` |
| Mask outgoing requests | `shared/egress.py` |
| Serve the local page | `entrypoints/web.py`, `entrypoints/_web_run.py`, `entrypoints/_owner.py` |

Everything personal lives in a private data folder outside the repository: SQLite, the Chrome profile and the traces. The résumés and letters of a search are in a temporary folder that goes when it ends. See [security](security.md).
