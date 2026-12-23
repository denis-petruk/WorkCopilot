# Architecture

WorkCopilot is one local Python program. The package is called `job_automation`. Business rules sit in the middle and know nothing about SQL, HTTP, Chrome or models. Two LangGraph graphs run the work: one for a whole run, one for the open questions on a form.

## Layers

```mermaid
flowchart TB
    E["entrypoints: terminal, local web page, wiring in bootstrap.py"]
    O["orchestration: run_graph, node modules, run_edges, form_graph"]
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

`tests/architecture/` scans imports and fails the build when a rule is broken. LangGraph may be imported only by the graph assembly (`run_graph.py`), the node files that pause for a person (`document_nodes.py`, `form_nodes.py`, `resolve_nodes.py`, which import `interrupt` and nothing else), `form_graph.py` and `bootstrap.py`. Browser automation is Patchright, never Playwright.

| Package | Owns |
| --- | --- |
| `candidate` | The confirmed profile, reading a résumé, removing personal data |
| `skills` | A catalog of skills and how they relate, and how much experience the profile proves |
| `jobs` | The search plan, duplicates, eligibility and ranking |
| `tailoring` | Choosing evidence, checking the draft against it, rendering the text |
| `forms` | Which field may be answered by whom, filling, the submission gate |
| `resolve` | Postings set aside and the questions that would free them |
| `shared` | Model interfaces, the egress guard, the retry, errors, trace rows |

## The automatic loop

`auto` and the web page call `run_auto` in `entrypoints/_auto.py`. It repeats small runs of the run graph, so memory and state do not grow with the number of postings.

```mermaid
flowchart TD
    S["Start"] --> W["Ask for missing work authorization"]
    W --> L["Search the boards, 0 model calls"]
    L --> Q{"Unhandled posting left?"}
    Q -->|no| X["Summary and exit, or wait with --watch"]
    Q -->|yes| R["One graph run, at most 5 postings"]
    R --> P{"Service unavailable?"}
    P -->|yes| Z["Pause 5, 15, then 30 minutes"]
    Z --> L
    P -->|no| C{"Daily limit, stop or no progress?"}
    C -->|yes| X
    C -->|no| L
```

The loop talks to the person through one protocol, `OwnerPrompts`, with four methods: `review`, `ask`, `pause` and `handoff`. The terminal and the web page each implement it. The loop holds one lock, so two runs cannot overlap. When a document still fails its check after one rewrite, the job is skipped and the person is told why.

## The run graph

`orchestration/run_graph.py` assembles 12 nodes, defined beside it in `posting_nodes.py`, `document_nodes.py`, `form_nodes.py`, `record_nodes.py` and `resolve_nodes.py`; `run_context.py` holds what a run keeps outside its graph state. Orange nodes make model calls and green nodes stop for the person.

```mermaid
flowchart TD
    START([START]) --> fetch_page
    fetch_page --> score_posting
    fetch_page --> resolve
    fetch_page --> report
    score_posting -->|"next posting"| score_posting
    score_posting -->|"none passed"| fetch_page
    score_posting --> rank
    score_posting --> report
    rank --> tailor
    tailor --> doc_review
    tailor -->|"parked by the gate"| record
    tailor -->|"no interactive form step"| form
    tailor --> report
    doc_review -->|"rewrite, limited"| doc_review
    doc_review -->|"approved"| form_fill
    doc_review -->|"skipped or cancelled"| record
    form --> record
    form --> report
    form_fill -->|"challenge"| captcha
    form_fill -->|"complete"| final_review
    form_fill -->|"parked"| record
    form_fill -->|"missing answer"| resolve
    captcha -->|"solved"| form_fill
    captcha -->|"timed out"| record
    final_review -->|"handed to the person"| record
    record -->|"next posting"| tailor
    record --> fetch_page
    record --> resolve
    record --> report
    resolve --> doc_review
    resolve --> form_fill
    resolve --> report
    report --> END([END])
    classDef model fill:#fdebd0,stroke:#a05a00,color:#111
    classDef person fill:#dff2e1,stroke:#2c6e35,color:#111
    class score_posting,tailor,form_fill model
    class doc_review,captcha,final_review,resolve person
```

**No node can click Submit.** `final_review` only hands the open form to the person, and neither the form service nor the page adapter has a submit step. `tests/architecture/test_no_programmed_submit.py` lists every place the code can act on a page control.

**State.** `RunState` in `run_edges.py` carries keys, counters, document hashes and the last decision. Postings, documents and page objects stay outside it. The form cursor stores page numbers and a phase, not field values.

**Routing.** Every edge is a pure function in `run_edges.py`, without LangGraph or model imports. An unknown value goes to `record` or `report`.

**Interrupts.** `doc_review`, `captcha` and `resolve` call LangGraph's `interrupt`. The driver asks the person and resumes with a plain value. Answers are saved separately and never placed in the resume value.

**State.** The run graph keeps its state in memory for one round only: nothing is resumed from disk, and recorded outcomes already stop a posting from being offered twice. Before an upload, each document is compared with its recorded hash.

A posting handed to the person is recorded as `SUBMIT_UNCONFIRMED` before they can click. From then on a crash, an error or a stop leaves that record, so the posting is never retried by itself; the owner is asked whether they submitted it (`entrypoints/_set_aside.py`, which also feeds the web page's set-aside list).

### Why a graph and not an agent choosing the next step

The order of the work is known, so a model has nothing useful to decide there. A graph gives me pauses that can wait for a person, resumable state and routes I can test one by one. It also keeps untrusted text away from control: a job posting can influence a sentence in a draft, not which step comes next. The cost is more code and a state version to maintain.

## The form graph

Form layouts vary too much for fixed rules alone, so this is the one place where a model chooses tools. `orchestration/form_graph.py` runs only for required open questions that are still empty (see the field policy in [security.md](security.md)).

```mermaid
flowchart LR
    START([START]) --> model
    model -->|"tool calls"| tools
    model -->|"empty answer, try again"| model
    model -->|"finished or limit reached"| END([END])
    tools -->|"continue"| model
    tools -->|"finished or limit reached"| END
```

- Limits: 8 model calls, 12 tool steps, 3 empty answers. A posting may spend at most 10 model calls on its form.
- It has 5 tools. None submits, and Python checks each one before it touches the page.
- Page text returns to the model inside `<untrusted_dom>` marks.
- It has no checkpointer, so page text and tool results are never written to disk.

## A model request on its way out

Services depend on `LLMPort` for structured answers and `LLMToolPort` for tool calls. `bootstrap.py` wraps the adapter in a fixed order.

```mermaid
flowchart LR
    S["Service"] --> T["Trace: counts and timings only"]
    T --> R["Retry: once, after a wait, when busy"]
    R --> C["Count calls"]
    C --> L["Lock: one request at a time"]
    L --> G["EgressGuard: masks identifiers"]
    G --> H["HTTP adapter"]
    H --> N["NVIDIA Build"]
```

The order matters. Retry sits outside the lock, so a waiting request does not block others. The guard sits next to the adapter, so every attempt passes through it. Answers are checked against a Pydantic schema before any rule reads them.

A résumé reading is then checked against the résumé (`candidate/domain/grounding.py`). Each value must be supported by the lines of its own entry, else it is left empty. A place and an employment type must be in the entry's header lines, so a duty that mentions remote work or the next entry's city is not borrowed. Other spellings of a stated value pass: accents, case, line wraps, "ON" for Ontario, "BSc" for Bachelor, "Jan 2024" for 2024-01. Prose may reword a few words but not add a number. The check compares words, so it cannot tell that two stated words were joined into a false claim.

Work is kept small as well. A résumé takes one model call per part, each repeated at most once. A posting is read once, and the result is cached by its text and prompt version. A version constant beside each prompt, matcher and renderer must change when its behavior does, or old cached results would hide the change.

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
| Serve the local page | `entrypoints/web.py`, `entrypoints/_web_run.py`, `entrypoints/_web_owner.py` |

Everything personal lives in a private data folder outside the repository: SQLite in WAL mode, the PDFs, the Chrome profile and the traces. See [security](security.md).
