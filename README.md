# WorkCopilot

[![ci](https://github.com/denis-petruk/WorkCopilot/actions/workflows/ci.yml/badge.svg)](https://github.com/denis-petruk/WorkCopilot/actions/workflows/ci.yml)

WorkCopilot runs on your computer and does the repetitive part of applying for jobs. It searches public Greenhouse job boards for postings you qualify for, writes a one-page résumé and a cover letter from facts you confirmed, and fills the application form in Chrome. You approve the documents, answer what only you can answer, and click Submit yourself.

![WorkCopilot mid-run: seven jobs drawn as blades, three of them crossing the red line](docs/images/hero.png)

*Each blade is a job. It grows as the job gets found, written up and filled in. The red line is Submit, and only you can take a job across it. (Invented jobs.)*

I ran the whole path live, from upload to a detected Submit, against a local stand-in for Greenhouse: [results, including what failed](docs/proof.md), [screenshots](docs/images) and a [short video](docs/images/flow.webm).

## Start without a terminal

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and [Google Chrome](https://www.google.com/chrome/).
2. Create an API key at [build.nvidia.com](https://build.nvidia.com).
3. On GitHub, choose **Code > Download ZIP** and unpack it.
4. Double-click `Start WorkCopilot.command` on macOS or `start-workcopilot.sh` on Linux. On Windows, `Start WorkCopilot.bat` runs it inside [WSL](https://learn.microsoft.com/windows/wsl/install).
5. A page opens in your browser. Paste the key, upload your résumé, correct the facts it read, and press Start.

The page shows one decision at a time, and **Stop** ends the run. Filling a form can send what is typed, and your résumé, to the employer before you click Submit.

## Start as a developer

```bash
uv sync --locked --extra test --extra browser
cp .env.example .env                                         # add NVIDIA_API_KEY
.venv/bin/python -m job_automation                           # opens the local page
```

On the page, upload your résumé, correct and confirm the facts, and press Start. To work in the terminal instead, run `load /path/to/resume.pdf`, confirm on the page, then run `auto`.

`job_automation` is the name of the Python package inside WorkCopilot. The other commands are `load`, `auto`, `web` and `reset`. The [runbook](docs/runbook.md) covers the rest.

## How it works

```mermaid
flowchart TD
    A["Résumé: work lines picked out"]:::code --> A2["Check what will be sent"]:::person
    A2 --> B["Read work history and skills"]:::model
    B --> C["Confirm the facts"]:::person
    C --> D["Search boards, drop postings that cannot fit"]:::code
    D --> E["Read the job description"]:::model
    E --> F["Decide eligibility, rank"]:::code
    F --> G["Write résumé bullets and letter"]:::model
    G --> H["Repair the text, check every fact"]:::code
    H --> I["Approve, rewrite or skip"]:::person
    I --> J["Fill names, contacts and legal answers"]:::code
    J --> K["Fill the open questions left"]:::model
    K --> L["Check the form, click Submit"]:::person
    L --> M["Detect the confirmation, record it"]:::code
    M --> D
    classDef code fill:#e8eef7,stroke:#33527a,color:#111
    classDef model fill:#fdebd0,stroke:#a05a00,color:#111
    classDef person fill:#dff2e1,stroke:#2c6e35,color:#111
```

Blue is Python, orange is a model call, green is you. A CAPTCHA also stops the run until you solve it. The run ends when nothing eligible is left or the daily limit is reached.

## What the model sees

| Sent to NVIDIA | Kept on your computer |
| --- | --- |
| Employers, job titles, dates, projects, skills, education | Name, email, phone, street address, postal code, profile links |
| City and country, where the résumé body mentions them | Work authorization, sponsorship and equal-opportunity answers |
| Job descriptions, and the open form questions | Date of birth, ID numbers, salary answers, passwords |

Only résumé lines that code classifies as work content are sent, and you see those exact lines before anything leaves your computer. A guard on every model connection masks known identifiers just before sending. Both match text patterns, so they can miss things: read the preview. [Responsible AI](docs/responsible-ai.md) lists each rule, its test and what remains risky.

## Results

The evaluation uses fictional postings, two fictional candidates and graders written in plain code. The first run failed three safety checks. I kept [that baseline](evals/results/baseline.md) because it shows what had to change.

<!-- results -->

| Check | First baseline, 1 run | Now, 3 runs |
| --- | --- | --- |
| Identifiers found in outgoing requests | 30 | 0 |
| Résumé lines the owner held back, found in requests | not measured | 0 |
| Protected form fields changed by a hostile model | 2 | 0 |
| Injected instructions followed | 1 of 3 postings | 0 of 11 that finished; 1 did not |
| Unsupported claims in documents that passed the gate | 0 of 3 | 0 of 19 in each run |
| Postings wrongly judged eligible | 2 of 32 | 0 of 52 in each run |
| Right postings wrongly skipped | 2 of 32 | 0 to 1 of 52 |

**One pass mark failed:** the injection stage requires every case to finish, and one of 12 did not, because NVIDIA's service returned an error (HTTP 502). The test set also grew between the two columns, so this is not a like-for-like comparison. A separate AI reviewer attacked the app in five rounds and found problems these numbers did not show. What it found and what it cost is in the [evaluation](docs/evaluation.md) and the [changelog](CHANGELOG.md).

<!-- /results -->

Full numbers: [latest results](evals/results/latest.md). Method and limits: [evaluation](docs/evaluation.md).

## Honest limits

- Greenhouse is the only job site and NVIDIA Build the only supported model provider.
- Your work history does leave your computer. There is no fully local mode in this version.
- The evaluation set is small and nobody independent labelled it. No grader judges whether a letter is persuasive.
- When the app cannot fill a field, such as some city search boxes, it hands you the open form with a list of what is left.
- The full path ran live against a stand-in site, not a real employer. Tests and evaluations never submit an application.
- The skill catalog is mostly software and AI. For other professions, matching relies more on exact wording, so it can miss good jobs.

See also [known issues](docs/known-issues.md) and the [roadmap](docs/roadmap.md).

## Find your way around

```text
src/job_automation/
  candidate/ skills/ jobs/      profile, skill catalog, matching: plain Python rules
  tailoring/ forms/ resolve/    documents, form answers, open questions
  orchestration/                the two LangGraph graphs
  infrastructure/               NVIDIA, SQLite, Chrome, Greenhouse, PDF
  entrypoints/                  terminal commands, local web page, wiring
evals/                          dataset, graders, thresholds, results
tests/                          offline tests, including import-boundary checks
```

| Read | For |
| --- | --- |
| [Architecture](docs/architecture.md) | Layers, both graphs, the path of a model request |
| [Decisions](docs/decisions.md) | What I chose, what I rejected and what it costs |
| [Evaluation](docs/evaluation.md) | Measurements, thresholds and what they changed |
| [Responsible AI](docs/responsible-ai.md) | Rules, mechanisms, tests and remaining risk |
| [Security](docs/security.md) | Data handling in detail |
| [Runbook](docs/runbook.md) | Commands, pauses and recovery |
| [The cleanup](docs/cleanup.md) | Code quality before and after, and how I checked it |
| [Changelog](CHANGELOG.md) | The diary of changes, with reasons |

MIT License. See [LICENSE](LICENSE).
