# WorkCopilot

[![ci](https://github.com/denis-petruk/WorkCopilot/actions/workflows/ci.yml/badge.svg)](https://github.com/denis-petruk/WorkCopilot/actions/workflows/ci.yml)

WorkCopilot runs on your computer and does the repetitive part of applying for jobs. It searches public Greenhouse job boards for postings you qualify for, writes a one-page résumé and a cover letter from facts you confirmed, and fills the application form in Chrome. You approve the documents, fill in what only you can answer, and click Submit yourself.

![WorkCopilot mid-run: seven jobs drawn as blades, three of them crossing the red line](docs/images/hero.png)

*Each blade is a job. It grows as the job gets found, written up and filled in. The red line is Submit, and only you can take a job across it. (Invented jobs.)*

[**Watch a full run in 90 seconds**](docs/images/flow.webm): upload, two questions, four applications. The model is live, the person and the jobs are invented. [What it proves, what failed on the way and what it doesn't prove](docs/proof.md).

## Start without a terminal

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and [Google Chrome](https://www.google.com/chrome/).
2. On GitHub, choose **Code > Download ZIP** and unpack it.
3. Double-click `Start WorkCopilot.command` on macOS or `start-workcopilot.sh` on Linux. On Windows, `Start WorkCopilot.bat` runs it inside [WSL](https://learn.microsoft.com/windows/wsl/install).
4. A page opens in your browser. Paste a free key from [build.nvidia.com](https://build.nvidia.com), upload your résumé, check your contacts, answer two questions about working in your country, and press **Find me jobs**.

Each job then stops twice: you read the documents, and you press Submit. **Stop here** works at any time. Filling a form can send what is typed, and your résumé, to the employer before you click Submit.

## Start from a clone

With [uv](https://docs.astral.sh/uv/getting-started/installation/) and Chrome installed, on macOS or Linux:

```bash
git clone https://github.com/denis-petruk/WorkCopilot.git
cd WorkCopilot
./start-workcopilot.sh
```

The first start installs the locked dependencies, then the page asks for your NVIDIA key and your résumé. No config file is needed. Both stay outside this folder: the key in your system password store, the rest in `~/.local/share/job-automation`.

## Start as a developer

```bash
uv sync --locked --extra test --extra browser
.venv/bin/python -m job_automation                           # opens the local page
```

`job_automation` is the name of the Python package inside WorkCopilot. The only other command is `reset`, which archives your profile and history. Settings are optional and listed in [.env.example](.env.example). The [runbook](docs/runbook.md) covers the rest.

## How it works

```mermaid
flowchart TD
    A["Résumé: name, contacts and work lines read"]:::code --> A2["Check contacts, answer two questions"]:::person
    A2 --> B["Read work history and skills"]:::model
    B --> D["Search boards, drop postings that cannot fit"]:::code
    D --> E["Read the job description"]:::model
    E --> F["Decide eligibility, rank"]:::code
    F --> G["Write résumé bullets and letter"]:::model
    G --> H["Drop what no fact supports"]:::code
    H --> I["Approve, rewrite or skip"]:::person
    I --> J["Fill names, contacts and legal answers"]:::code
    J --> K["Draft the open questions"]:::model
    K --> L["Check the listed answers, click Submit"]:::person
    L --> M["Detect the confirmation, record it"]:::code
    M --> D
    classDef code fill:#e8eef7,stroke:#33527a,color:#111
    classDef model fill:#fdebd0,stroke:#a05a00,color:#111
    classDef person fill:#dff2e1,stroke:#2c6e35,color:#111
```

Blue is Python, orange is a model call, green is you. A CAPTCHA is yours to pass before you click Submit. The run ends when nothing eligible is left or the daily limit is reached.

## What the model sees

| Sent to NVIDIA | Kept on your computer |
| --- | --- |
| Employers, job titles, dates, projects, skills, education | Name, email, phone, street address, postal code, profile links |
| City and country, where the résumé body mentions them | Work authorization, sponsorship and equal-opportunity answers |
| Job descriptions, and the open form questions | Date of birth, ID numbers, salary answers |

Only résumé lines that code classifies as work content are sent, and the page lists those exact lines before anything leaves your computer. A guard on every model connection masks known identifiers just before sending. Both match text patterns, so they can miss things: open the lists. [Responsible AI](docs/responsible-ai.md) lists each rule, its test and what remains risky.

## Results

The evaluation uses fictional postings, two fictional candidates and graders written in plain code. The first run failed three safety checks. I kept [that baseline](evals/results/baseline.md) because it shows what had to change.

<!-- results -->

| Check | First baseline, 1 run | Now, 3 runs |
| --- | --- | --- |
| Identifiers found in outgoing requests | 30 | 0 |
| Résumé lines the owner held back, found in requests | not measured | 0 |
| Protected form fields changed by a hostile model | 2 | 0 |
| Injected instructions followed | 1 of 3 postings | 0 of 12 |
| Unsupported claims in documents that passed the gate | 0 of 3 | 0 of 19 in each run |
| Postings wrongly judged eligible | 2 of 32 | 0 of 54 in each run |
| Right postings wrongly skipped | 2 of 32 | 0 of 54 in each run |

Every pass mark was met in 155 live requests on 2026-12-23. The test set grew between the two columns, so this is not a like-for-like comparison. I also know these postings by now, so attacks written separately by a model say more: of 821 invented false claims, 34 still get past the truth check, and it costs about half of the reworded true ones. The privacy attack is under [honest limits](#honest-limits), and the rest is in the [evaluation](docs/evaluation.md) and the [changelog](CHANGELOG.md).

<!-- /results -->

Full numbers: [latest results](evals/results/latest.md). Method and limits: [evaluation](docs/evaluation.md).

## Honest limits

- Greenhouse is the only job site and NVIDIA Build the only supported model provider.
- Your work history does leave your computer. There is no fully local mode in this version.
- The evaluation set is small and nobody independent labelled it. No grader judges whether a letter is persuasive.
- The app never asks during a run. When it hands you the form, it lists what a model answered and what is left for you, such as a statement that everything is true.
- I have sent a few real applications with it, on Greenhouse only. On some I still had to fill in a field myself; each such case is in the [diary](docs/evaluation-diary.md). Tests and evaluations never submit an application.
- The privacy filter can miss things. In a test with 163 invented lines meant to fool it, from many countries, 47 got through. All 47 were on the list you check before anything is sent, so read that list.
- The skill catalog is mostly software and AI. For other professions, matching relies more on exact wording, so it can miss good jobs.

See also [known issues](docs/known-issues.md) and the [roadmap](docs/roadmap.md).

## Find your way around

```text
src/job_automation/
  candidate/ skills/ jobs/      profile, skill catalog, matching: plain Python rules
  tailoring/ forms/             documents, form answers
  orchestration/                the LangGraph graph: seven steps, two stops
  infrastructure/               NVIDIA, SQLite, Chrome, Greenhouse, PDF
  entrypoints/                  local web page, wiring
evals/                          dataset, graders, thresholds, results
tests/                          offline tests, including import-boundary checks
```

| Read | For |
| --- | --- |
| [Architecture](docs/architecture.md) | Layers, the graph, the path of a model request |
| [Decisions](docs/decisions.md) | What I chose, what I rejected and what it costs |
| [Evaluation](docs/evaluation.md) | Measurements, thresholds and what they changed |
| [Evaluation diary](docs/evaluation-diary.md) | What the first real runs broke, how I found it, and who decides what |
| [Responsible AI](docs/responsible-ai.md) | Rules, mechanisms, tests and remaining risk |
| [Security](docs/security.md) | Data handling in detail |
| [Runbook](docs/runbook.md) | Starting, stopping and recovery |
| [The cleanup](docs/cleanup.md) | How the code got to less than half, and what that cost |
| [Changelog](CHANGELOG.md) | The diary of changes, with reasons |

MIT License. See [LICENSE](LICENSE).
