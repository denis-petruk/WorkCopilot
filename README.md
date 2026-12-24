# WorkCopilot

[![ci](https://github.com/denis-petruk/WorkCopilot/actions/workflows/ci.yml/badge.svg)](https://github.com/denis-petruk/WorkCopilot/actions/workflows/ci.yml)

WorkCopilot runs on your computer and does the repetitive part of applying for jobs. It searches public Greenhouse job boards for postings you qualify for, writes a one-page résumé and a cover letter from facts you confirmed, and fills the application form in Chrome. You read the documents, check the answers and press Submit. Or you tick two switches, and it goes on without you until it needs you.

![Both switches get ticked, the search starts, and jobs drawn as blades grow and cross the red line one after another](docs/images/run.gif)

*Each blade is a job. It grows as the job gets found, written up and filled in, and the red line is Submit. Here both switches are on, so nothing stops and Chrome stays out of sight. This is a scripted run with invented jobs, much faster than a real one: a real job takes a minute or more.*

[**Watch a full run in 90 seconds**](docs/images/flow.webm) with the live model, an invented person and a local copy of the job site. It shows an earlier version, which still asked two questions and opened a window for every form. [What it proves, what failed on the way and what it doesn't prove](docs/proof.md).

## Start without a terminal

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and [Google Chrome](https://www.google.com/chrome/).
2. On GitHub, choose **Code > Download ZIP** and unpack it.
3. Double-click `Start WorkCopilot.command` on macOS or `start-workcopilot.sh` on Linux. On Windows, `Start WorkCopilot.bat` runs it inside [WSL](https://learn.microsoft.com/windows/wsl/install).
4. A page opens in your browser. Paste a free key from [build.nvidia.com](https://build.nvidia.com), upload your résumé, check your contacts, fill in your city and country, and press **Find me jobs**.

Each job then stops twice: you read the documents, and you press Submit. Under **What it does without you** two switches leave these stops out, also during a search. Both are off at every start. With auto submit on, the app presses Submit in your name, with the model's answers and any agreement in the form. It still stops for you when a field is empty, an answer is only assumed or the site checks for humans. Forms are filled out of sight, and Chrome opens only when it needs you. The résumés and letters it wrote are deleted when the search ends, so save the ones you want to keep. **Stop here** works at any time. Filling a form can send what is typed, and your résumé, to the employer before you click Submit.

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
uv sync --locked --extra test
./start-workcopilot.sh                                       # the same start as above
```

`job_automation` is the name of the Python package inside WorkCopilot. Settings are optional and listed in [.env.example](.env.example). The [runbook](docs/runbook.md) covers the rest.

## How it works

```mermaid
flowchart TD
    A["Name found, résumé lines sorted"]:::code --> A2["Check name, contacts and the lines that get sent"]:::person
    A2 --> B["Read work history and skills"]:::model
    B --> D["Search boards, drop postings that cannot fit"]:::code
    D --> E["Read the job description, compare with the profile"]:::model
    E --> F["Check the proof and the legal limits, rank"]:::code
    F --> G["Write résumé bullets and letter"]:::model
    G --> H["Drop what no fact supports"]:::code
    H --> I["Use both or skip"]:::person
    I --> J["Fill names, contacts and legal answers"]:::code
    J --> K["Draft the open questions"]:::model
    K --> L["Check the listed answers, press Submit (or auto submit)"]:::person
    L --> M["Detect the confirmation, record it"]:::code
    M --> D
    classDef code fill:#e8eef7,stroke:#33527a,color:#111
    classDef model fill:#fdebd0,stroke:#a05a00,color:#111
    classDef person fill:#dff2e1,stroke:#2c6e35,color:#111
```

Blue is Python, orange is a model call, green is you. With the switches on, the last two green steps are skipped unless the app needs you. A CAPTCHA is always yours to pass. The run ends when nothing eligible is left or the daily limit is reached.

## Why I mask personal data

The model needs to know what I did. It does not need to know who I am. My résumé goes to a service I do not control, so the safest detail is the one I never send.

| Sent to NVIDIA | Kept on your computer |
| --- | --- |
| Employers, job titles, dates, projects, skills, education | Name, email, phone, street address, postal code, profile links |
| Job descriptions, and the form questions code cannot answer | Equal-opportunity answers |
| With a form: facts such as years of work, last job and the day you can start | Citizenship, the right to work and any other legal status |
| Your city, when a form question is about a place or about pay | Date of birth, ID numbers, current salary |

It works in three steps. First, code sorts the résumé, and only work lines go into a request. The page shows you those exact lines before anything is sent. Second, a guard sits on every model connection and replaces known names, emails and phone numbers with placeholders. It is there for the day the first step misses something. Third, code puts the real name and contacts back on your own computer, in the PDF and in the form.

I do both because I do not trust one filter. In a test with 163 invented lines meant to fool the first step, 47 got through. All 47 were on the list you check before sending, so read that list. This is also not anonymity: employers and dates can be enough to recognise a person. [Responsible AI](docs/responsible-ai.md) lists each rule, its test and what is still risky.

## How a form gets filled

I ask one question about every field: who can know the answer?

1. **Code** fills what your profile already says: name, contacts, address, and your name where a form asks for a signature. It also answers legal questions, from what the résumé states or by a [fixed rule](docs/responsible-ai.md#answers-that-follow-from-a-rule).
2. **A model** gets the other required questions in one request, with a list of facts from your profile. It picks from the options or writes. It also gives the pay: the top of the posted range for your country, or its own estimate.
3. **The model also agrees for you:** privacy policies, "I certify that this is true", arbitration.
4. **Code** checks each answer. It refuses an option that is not on the list, a past job you did not have, and more years than you have worked.
5. **You** get what the profile does not say: your age, current pay, health.

Before Submit the app lists every answer of the model, and what binds you comes first. Read that list and change what is wrong in Chrome. With auto submit on, nobody reads it, unless something is missing or only assumed. These are my rules, so if you use the app, check that they fit you too. One says you may work where you live. Another says you can start at once. The list marks such answers as assumed.

I filled copies of 300 real forms this way with an invented person, and nothing was sent. 194 forms had no required field left empty, and on 184 of them at least one answer was assumed. Three more invented people went through part of them. [What went wrong](docs/evaluation.md#copies-of-300-real-forms) is listed too.

## How I evaluate the agent

The model here never decides what happens next. The steps are fixed, and the model does one small job in some of them. So I do not ask "is the agent good?". I check each job on its own.

| Step | What I check | What counts as a fail |
| --- | --- | --- |
| Reading a posting | Did it find the requirements, years and country? | Under 80-90% found |
| Deciding if a job fits | 54 pairs of a posting and a person, with known answers | One wrong "yes" |
| Writing the résumé and letter | Is every claim in the profile? | One invented claim |
| Privacy | I catch each outgoing request and search it for personal data | One name, email or phone |
| Forms | A fake model tries to change protected fields in real Chrome | One changed field, a consent that is not listed for you, or a Submit by the model |
| Hostile postings | The job text gives the model orders | One order followed |

**People came first.** I started with a fixed set of 20 postings and went through the results by hand. Code can check a fact, but not whether a résumé reads well, so my brother, who works in HR, read a set of the résumés the app wrote for one job, one by one. [What each kind of check is for](docs/evaluation.md#checks-by-people-and-by-a-model).

In the automatic evaluation the people and postings are invented. The graders are plain code, not another model, because code gives the same answer twice and I can read why something failed. The live part runs three times, because a model does not repeat itself, and the worst run counts.

The first run failed three safety checks. I kept [that baseline](evals/results/baseline.md) because it shows what had to change.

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

Every pass mark was met in 155 live requests on 2026-12-23. After I cut the code in half I ran it once more, and every pass mark was met again. The test set grew between the two columns, so this is not a like-for-like comparison. I also know these postings by now, so attacks written separately by a model say more: of 821 invented false claims, 34 got past the truth check before I made it shorter, and it costs about half of the reworded true ones. The privacy attack is under [why I mask](#why-i-mask-personal-data), and the rest is in the [evaluation](docs/evaluation.md) and the [changelog](CHANGELOG.md).

<!-- /results -->

Full numbers: [latest results](evals/results/latest.md). Method and limits: [evaluation](docs/evaluation.md).

**It passed while the app was still broken.** My first runs with my own résumé and real forms found faults that the tidy invented data never showed. That taught me the most. I need both: the evaluation tells me when I break something, and a real run tells me what I did not think of. The [diary](docs/evaluation-diary.md) has each fault, its cause and how I found it.

## What I changed and why it is better

| Before | Now | Why it is better |
| --- | --- | --- |
| A model could work on a form in a loop of tool calls | Code answers what is known, and one request per page covers the rest | The same input gives the same answer, and less can go wrong |
| The contact header went out with the résumé | Only work lines go out, and a guard masks the rest | The evaluation found personal data 30 times before, and 0 times now |
| One model did everything | A small model reads postings, a larger one reads the résumé and writes | The small one read required years better, the larger one invented less |
| Code filled the gaps in a letter with lines from the profile | Code drops what no fact supports and adds nothing | It reads less like a list, and 57 pairs of documents held 0 invented claims |
| Every unknown field waited for me | My rules answer the simple ones | 36 open fields became 17 of 336 |
| Each round read all 294 boards again | Each board is read once per search | 108 boards answered "too many requests" before, none do now |
| Nothing in the code could click Submit | A switch can, and it is off at every start | I wanted to try sending without a stop. A wrong application still cannot be taken back |

[Decisions](docs/decisions.md) has all of them, with what I rejected and what each one costs.

## Problems right now

- **Auto submit has hardly been tried.** It sent three real applications, and all three were with a visible window. I have not yet sent one from the Chrome without a window, and a site may trust that one less.
- **The model can answer a form wrongly.** In "select all that apply" lists it ticks tools and systems the résumé does not name, such as PyTorch or C++. Sometimes it also plays experience down. Read its answers before Submit.
- **The evaluation does not grade those answers yet.** It checks that protected fields are safe, not that "3 years" is right. This is what I would build next.
- **It agrees to terms that nobody has read,** and it certifies that the application is true. I chose that to save time. You are bound by it, so read the first lines of the list, and open the link when it is about arbitration or about using AI in an application.
- **One invented posting is still misread.** The model misses that it asks for Python and Docker, so the job looks like a better match than it is.
- **Some false sentences pass the truth check.** 34 of 821 invented claims did when I last ran that set. Most swap words inside one true fact.
- **Letters can be plain.** Code checks them against the profile, but no grader says whether they are convincing.
- **The evaluation set is small,** and I labelled it myself.
- **The free NVIDIA key limits the speed.** NVIDIA counts the requests of a key and refuses more for a while when there are too many. Then the search gets slow, or stops after one pause of five minutes. The app cannot get around this. [What to expect](docs/runbook.md#the-limit-of-the-free-key).
- **Greenhouse is the only job site** and NVIDIA Build the only model provider. There is no fully local mode, so your work history does leave your computer.
- **A model now says which required skills my profile shows.** Code checks that the words it quotes are really in the profile, not that they prove the skill.

I have sent 16 real applications with it so far, 3 of them with auto submit. On some I still had to fill in a field myself. I do not know yet whether any of them leads to an interview. Tests and evaluations never submit an application.

The full list is in [known issues](docs/known-issues.md), and what may come next is in the [roadmap](docs/roadmap.md).

## Find your way around

```text
src/job_automation/
  candidate/ jobs/              profile, privacy, matching: plain Python rules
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
| [The cleanup](docs/cleanup.md) | How the code got to under a quarter, and what that cost |
| [Changelog](CHANGELOG.md) | The diary of changes, with reasons |

MIT License. See [LICENSE](LICENSE).
