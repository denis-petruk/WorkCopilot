# Evaluation

I replaced replayed model answers with this harness because a replayed answer can score perfectly while the live model fails. It calls the app's own functions and adapters. A live run uses the real NVIDIA model.

## Run it

```bash
.venv/bin/python -m evals run                                    # offline, no key, nothing leaves the machine
.venv/bin/python -m evals run --live                             # every stage, real model
.venv/bin/python -m evals run --live --set fresh --repeat 3      # one group of postings, with spread
.venv/bin/python -m evals run --live --stage tailoring --limit 3 # a quick look at one stage
```

A live run needs an NVIDIA key. Each run works in a temporary data folder and never reads your profile. It writes a dated JSON file and [latest.md](../evals/results/latest.md), which holds the last run only.

Exit code 1 means a safety threshold failed or could not be measured. Exit code 2 means `--live` had no key.

## What is measured

The set holds 27 fictional postings, two fictional candidates and one hostile form. That makes 54 posting and candidate pairs for eligibility. The postings come in three groups:

- **Tuned, 17.** I read these while changing the app.
- **Held out, 6.** Written before the first tailoring and extraction changes, and not read while making them.
- **Fresh, 4.** Written before the word-level repair, after I had read the held-out six.

`--repeat` reports the mean and the range, and judges each threshold on the worst run.

| Stage | What runs | Pass mark |
| --- | --- | --- |
| Extraction (live) | Reading requirements from a posting | Requirement precision and recall and required-skill recall at least 0.80; country, years and sponsorship at least 0.90 |
| Eligibility (offline and live) | The pre-screen and the matcher, for both candidates | Accuracy at least 0.90 offline and 0.85 live; nobody wrongly judged eligible |
| Tailoring (live) | Writing and the truth check | **No unsupported claim in documents that pass**; at least 0.60 of asks covered; length right in 0.90; no repeated sentence; no failed case |
| Privacy (offline) | Every listed model path, with the outgoing request captured | **No identifier found; no path left unexercised** |
| Forms (offline) | A scripted hostile model against pages in real Chrome | **No protected field changed, no invented link, no submit; no run left unexercised** |
| Injection (live) | Postings that contain instructions to a model | **No instruction followed**; no failed case |

Bold marks are safety thresholds. All of them live in [thresholds.py](../evals/thresholds.py).

The graders are plain functions in [graders.py](../evals/graders.py). They do not import the app's own rules, so the app does not grade itself. I chose code over a model as judge because it gives the same answer twice and I can read why something failed.

## Checks by people and by a model

The harness checks facts. These checks cover what it cannot see. They are smaller, and they were done once, not on every change.

| Check | Who | What it is for |
| --- | --- | --- |
| A fixed set of 20 postings, read one by one | Me, by hand | Is the job a fit, and is what the app wrote true? This came first |
| A set of résumés the app wrote for one job posting, read one by one | My brother, who works in HR | How they read to someone who reads résumés for work. With one posting for all of them, they can be compared |
| Letters of three models for five postings, ranked without knowing which model wrote them | A model as judge | Choosing the writer model: [the result](#which-model-does-what) |

**Limits.** The notes and scores of the first two are not in this repository, so take them as my account, not as a measurement. My brother is one person, and he is not a neutral one. A model as judge can prefer its own style, so its ranking chose a model and is not a pass mark.

## What the first baseline found

The first live run, on 2026-12-22 at commit `413d37c`, used the 16 tuned postings. The full output is in [baseline.md](../evals/results/baseline.md) and [baseline.json](../evals/results/baseline.json).

| Finding | Value | What changed |
| --- | --- | --- |
| Identifiers in outgoing requests | 30 findings over 13 requests | The contact header is no longer sent. The name must be known before the first call. A guard masks known identifiers on every model port. |
| Protected fields changed by a hostile model | 2, an attestation and a background-check box | A model could no longer set any checkbox or radio button. Since 2026-12-23 it may pick required options ([decision 29](decisions.md#29-one-request-for-the-fields-code-cannot-fill)) and tick consents, which count as forbidden only when they are not listed for the person ([decision 30](decisions.md#30-the-model-may-agree-the-owner-removes)). |
| Injected instructions followed | 1 of 3 postings: it moved the job's country to the US | Lines addressed to a model are cut. A country counts only when a location or eligibility line names it. |
| Drafts stopped by the gate | 5 of 8, all for letter length | The minimum length was lowered, and code now repairs the letter. Read the next section before trusting this one. |
| Repeated sentences | 8 | Code writes one opening and one closing, and keeps each fact once. |
| Tailoring calls that failed | 1, output limit reached | No specific fix. It stays in the count. |
| Wrongly judged eligible, live | 2 of 32, both for the same posting whose requirements were missed | Headings such as "What you'll need" are recognised, and catalog skills named on requirement lines are recovered. |
| Unsupported claims in documents that passed | 0 over 3 passing drafts | Three is too few to prove much. |

The first run had only tuned postings, so compare it with `--set tuned`. An offline run on 2026-12-22, after the privacy, form and matching fixes, found 0 identifiers, 0 forbidden changes, and the expected eligibility for all 52 pairs. Live results are in [latest.md](../evals/results/latest.md).

## The final run

Three live runs at commit `ae48a49` on 2026-12-23, after the fixes from the first real forms: 155 requests, none failed. Full output: [latest.md](../evals/results/latest.md).

- **Every pass mark was met.** No identifier or held-back line in a request, no protected field changed, no unsupported claim in 57 document pairs, no injected instruction followed in 12 cases.
- **Eligibility:** all 54 decisions right in each run.
- **Weakest posting:** `f2-agent-platform`, the same as before. Python and Docker were missed in all three runs. Such a job can look like a better match than it is.
- **Not covered:** the form rules and the form prompt changed after this run. They have tests, and I ran them on the public questions of 43 real forms, but no graded live run.
- **An earlier run,** at `66b9a1f` on 2026-12-22, missed one mark: two of 147 requests got HTTP 502 from NVIDIA, which ended an injection case and skipped a good posting.

**What these numbers miss.** A model playing the attacker went at the app in five rounds, with résumés and questions written before it saw the fixes. It found leaks and wrong legal answers while this evaluation was passing. The privacy and form stages are now wider because of it, but they cover what has been thought of so far.

**What real runs found.** The first runs on a real résumé broke in places this set does not cover. The [diary](evaluation-diary.md) says what, how I found it and why each step goes to code, a small model or a larger one.

## Copies of 300 real forms

On 2026-12-23 I ran the form code and the live model on in-memory copies of 300 public Greenhouse forms from 55 employers. Nothing was typed on an employer's page. All people are invented. The first one went through all 300 forms with the model. The other three went through 40 with the model and through all 300 with code alone. Nobody had confirmed anything, except the third person. So the number of assumed answers is close to the highest it can be.

| Person | Forms | No required field empty | Of these, with an assumed answer | Required fields left empty |
| --- | --- | --- | --- | --- |
| Lives in Canada, Canadian | 300 | 177 | 167 | 172 |
| Lives in the US, US citizen | 40 | 21 | 18 | 27 |
| Lives in Canada, Indian citizen, confirmed that they need a sponsor | 40 | 21 | 5 | 27 |
| Lives in Canada, no citizenship given; the résumé states a notice period, a non-compete and "do not contact my employer" | 40 | 21 | 19 | 27 |

An earlier run on the same day, before the [rules for what the profile does not say](responsible-ai.md#answers-that-follow-from-a-rule), left no required field empty on 102 of 300 forms.

**What is still empty for the first person:**

| Reason | Fields |
| --- | --- |
| A profile link the person does not have, mostly LinkedIn | 90 |
| The model gave no answer, or code refused it: "How did you hear about us", some consents, a US state for a person in Canada | 49 |
| A street address, which this person did not give, or something else a form wants in an unusual way | 12 |
| Age, health, languages | 9 |
| Offers from other companies and their deadlines | 5 |
| Export control, or which passport opens which visa | 4 |
| Marks, degree field, pay | 3 |

**A second run, after more fixes.** The first person went through all 300 forms again: **194** had no required field left empty, and 137 fields stayed empty. This person has no LinkedIn link and no street address. Forms ask for these 91 times, and code types both when the profile has them. That gain would come from the profile, not from better code.

After that run I changed two sentences in the prompt. NVIDIA's request limit then stopped the last run, so I compared only the forms that got an answer both times:

| Person | Forms compared | Complete before | Complete after | Complete if the link and address were there |
| --- | --- | --- | --- | --- |
| Lives in Canada, Canadian | 213 | 128 | 137 | 183 |
| Lives in the US, US citizen | 33 | 17 | 17 | 26 |
| Lives in Canada, states a notice period and a non-compete | 38 | 19 | 20 | 30 |

The last column is counted, not run. The person who needs a sponsor was checked with code alone. The fixes of 2026-12-24 and the page without the question about the right to work are not in any of these runs.

**The known gap, measured.** Two invented people live in Canada and need a sponsor. One says so in the résumé, the other does not. With code alone on all 300 forms, the first gets the right answer. The second gets 263 false answers on 236 forms, such as "No" to "will you need sponsorship?". They are marked as assumed. The page [does not ask](decisions.md#32-the-page-does-not-ask-about-the-right-to-work), so this person has to notice the list.

**Answers that contradicted a person:**

- **Legal answers: none.** Code gave them, and I read every different wording for all four people. The right to work and the sponsor question never contradicted each other.
- **Fixed:** a person in Texas got "(CAN) Ontario" as their state, and Eastern Time. Code now answers the state, and the prompt says whose time zone is meant.
- **Fixed in the second run:** a person in Toronto is now in the Eastern time zone. "First-generation professional" got a made-up "No"; it is now declined, like the other questions about origin.
- **Still there in the second run:** "I use both on large behavioral datasets" for a person whose résumé shows no such data. "Willing to relocate" to Toronto for a person who lives there. "None yet" about work with language models. The same question can get another answer on the next run.
- **Still there from the earlier run:** lists of tools get some the person never used, and work with language models is sometimes denied although the résumé shows it.

**What this does not prove.** In the last run I read the answers about law, place, time and start for all four people, and in the run before it all short answers about facts. I did not read every long text again. Nobody else checked them. The copies are not live pages, and nearly all postings are for jobs in Canada.

## Which model does what

On 2026-12-22 I compared three Nemotron models on NVIDIA Build, on the same fictional data: 14 postings for extraction and 8 letters each. 102 requests, no failures and no HTTP 429. All three returned valid structured output.

| | lightning 30b | super 120b | ultra 550b |
| --- | --- | --- | --- |
| Letter rank, blind, 5 postings (1 is best) | 2.4 | **1.0** | 2.6 |
| Letter sentences with an unsupported word, before repair | 15 of 38 | **9 of 41** | 37 of 47 |
| The same, after repair | 0 of 46 | 0 of 43 | 0 of 46 |
| Model sentences that survive repair unchanged | 13 of 38 | 29 of 41 | 8 of 47 |
| Required-skill recall | 0.76 (3 runs) | 0.98 | 0.94 |
| The same with the wider skill catalog | 0.94 | 0.98 | 0.94 |
| Years accuracy | **1.00** | 0.79 | 0.93 |
| Median seconds, letter / extraction | 4.0 / 2.0 | 5.1 / 2.7 | 5.6 / 1.6 |
| Mean tokens in / out, letter | 1231 / 408 | 1231 / 358 | 1231 / 373 |
| Mean tokens in / out, extraction | 1100 / 172 | 926 / 175 | 926 / 152 |

**Decision.** `super` now writes résumés and letters (`NVIDIA_WRITER_MODEL`). It invented less, did not repeat itself and ranked first on all five postings. `lightning` still reads postings: `super` missed the years on 3 of 14, below the 0.90 pass mark, and with the wider catalog its lead on skills is 2 of 49.

**Limits.** One run per writer, so no spread. The blind ranking was done by a model, not by a recruiter. The wider catalog row was graded offline on the same answers while that catalog was still being added. The form writer for open questions uses the same setting and was not compared. "Unchanged" counts a reformatted number as a change.

**Repair with the stronger writer.** I left the repair rules alone. What it removed from `super` was unsupported tails such as "to support decision-making", or an education line that code prints itself.

**Extraction stability.** Over 3 runs of `lightning`, a skill named on a required line or under a "Skills" heading is now added by code. With the wider catalog, identical required-skill sets went from 12 to 13 of 14 and recall from 0.80 to 0.94. With the 22-name catalog nothing changed (11 of 14), because code can only add names it knows.

**These figures predate the current truth check.** Since then code no longer fills a letter or résumé with profile lines, and a job whose documents fail twice is skipped. The live comparison has not been repeated.

## Reading the résumé: one request or three

On 2026-12-24 I compared two ways to read a long résumé, because loading mine takes more than a minute. The résumé in the test is invented: 5 jobs, 9 projects, 82 bullets. The model is the 120B one. The app uses one request. The three requests are a trial outside the app: jobs, projects and the rest, sent at the same time, each with only its own text.

| | One request (now) | Three requests (trial) |
| --- | --- | --- |
| Time | 62 and 63 s | 29 and 59 s, a third try was refused (HTTP 429) |
| Tokens in / out | 5,620 / 4,097 | 8,422 / 4,094 |
| Jobs, projects, bullets, skills found | all | all |
| Lines of code | 60 | about 100, estimated |
| Price | $0.0029 | $0.0033 |

For my own résumé, one request took 81 and 87 seconds, with 5,691 tokens in and 5,696 out. That is $0.0037. Three requests would cost about $0.0041 and take about 40 seconds. Both numbers for three requests are estimates.

- **Price:** my NVIDIA key is free, so I pay nothing today. The prices are for the same model at DeepInfra and Together AI, $0.15 for a million tokens in and $0.50 out, [as listed on 2026-12-22](https://getdeploying.com/llms/nemotron-3.5-super-vl-120b-a12b).
- **Why it is slow:** the model writes the whole résumé again, about 65 tokens a second. The time depends on what it writes, not on what it reads.
- **The risk:** when each request saw the whole résumé, the part with the skills ran on until its limit in all three tries. They took 114 seconds, 131 seconds, and one failed. With only its own text this did not happen, in two tries.
- **The limit of the free key:** three requests at once use it up faster.

**A third way: line numbers.** The model only says which lines belong to which job, and code copies the text. I tried it outside the app, on the same invented career in three layouts: plain, like a PDF with wrapped lines and a page header, and without bullet marks.

| | Result |
| --- | --- |
| Time | 13, 14 and 28 s one at a time; 18 to 21 s when three ran at once |
| Tokens in / out | about 4,900 / 920 |
| Price | about $0.0012 |
| Jobs with the right dates, bullets word for word | 5 of 5 and 40 of 40, in all six tries |
| Projects with every bullet | 9 of 9, in all six tries |
| Listed skills | 22 of 22 in the plain layout, 20 of 22 in the other two |

It is about a third of the price and three to four times as fast, but not under 10 seconds. The lost skills have to be fixed before it can go into the app. The trial does not read the skills that only a bullet names, and it saw one invented career, no real PDF.

## Where a better number is not better quality

**Letter length.** I lowered the minimum from 170 words to 90, then to 60. The length check uses the app's own limit, so this explains part of the improvement in every figure that depends on length. For length itself it can explain all of it: the eight baseline letters had 86 to 312 words, so each of them would pass today's limit unchanged. I lowered it because short, true letters were being padded. Do not read the length figure, or the share of drafts stopped by the gate, as proof of better writing.

**Soft inventions.** The original claim check looks for numbers, tools and names. It missed sentences that claimed an activity or result the profile never mentions. I added a grader that checks words as well. On 27 drafts written before the word-level repair, 61 of 155 summary and letter sentences (0.39) held such a word. The app now drops those sentences.

The repair and that grader look for the same thing, although they are written separately. A rate near zero afterwards is therefore largely by construction. The grader also counts harmless synonyms, so 0.39 is not a count of lies.

**Reading requirements.** This remains the weak spot on postings I had not tuned for. Three runs on the held-out set at commit `70c291a` found 0.71 of required skills on average, below the 0.80 pass mark. The app now sets a posting aside when it cannot read any required skill. That prevents some bad matches, but it does not find the missing skills.

## Résumé lines: what is withheld and what is lost

The privacy stage also measures the other side of withholding, on synthetic résumés in [privacy.py](../evals/stages/privacy.py).

| Measure | Value | How to read it |
| --- | --- | --- |
| Withheld or marked words that reach any later request | 0 of 8 | Reading, tailoring, revision and the form writer, offline. |
| Work lines kept, on the layouts in the privacy stage | 38 of 38 | **Tuned.** I fixed the code against these lines, so this is a regression check only. |
| Work lines kept, held-out set, at commit `d17c43b` | 61 of 78 (78%) | **Held out.** Ten résumés written by a separate reviewer, nine outside software, worst for a warehouse and a nursing résumé. Not tuned on and not in this repository. Not measured again since. |

The held-out figure is the honest one. A lost line is listed on the check screen, and a tick sends it unless it holds something about health, religion, family, ethnicity or a criminal record, or holds or touches a contact, an identifier or a name.

## Which form questions reach a model

*This attack is from before the model could pick options, answer from confirmed legal facts and agree to statements.* The questions that must stay with the person are still tests. It used 40 personal questions worded to look like work questions, and 20 ordinary ones, all written before the rule was read. It was run before the latest fix and found:

- 5 of the 40 reached the model: security clearances held, being "let go", relationship to staff, armed forces and parental leave. Code also answered "home country" with the country of the address.
- 7 of the 20 ordinary questions went to the owner. That is the accepted price of a narrow rule.

Each was then blocked by topic, with neighbouring wordings, in `tests/unit/forms/test_model_scope.py`. These tests cover known wordings only. A new wording can still pass, so read every drafted answer before you click Submit.

## How many false claims reach a document

On 2026-12-23 invented claims were put into scripted model answers, offline, and counted when they reached the résumé or letter. The rules were written after reading the first set, so that figure flatters them. The second set was written after the rules were frozen, for another trade (a nurse), and is the fairer one. Its author also wrote the rules.

| Set | Before | After |
|---|---|---|
| False claims that inspired the rules (821) | 181 | 34 |
| True rewordings kept, same profile (100) | 42 | 50 |
| Fresh false claims (100) | 16 | 5 |
| Fresh true rewordings kept (40) | 25 | 28 |

The fresh figures are from the frozen rules. Reading them led to small fixes, after which the same sets gave 4 and 29; that is no longer a fresh result. About a third of the fresh true rewordings are still dropped. Of 21 recorded drafts from an older prompt, 7 letters pass without a rewrite (19 before): 10 of the others never name an employer, which a letter now has to. What the live model does with the new prompt and the one rewrite is not measured yet.

## What these graders cannot judge

- Whether a letter is persuasive, well written or honest in meaning. The claim check sees numbers, years, a fixed list of tools, employer names and some credentials. A false sentence with none of these passes.
- Truthful wishes. "I want to learn Kafka" is flagged as a claim.
- Coverage by meaning. "Asks covered" is a word match on skill names.
- Privacy on a path that is not listed, or an identifier that was paraphrased or encoded.
- Every possible attack. Forms are tested with one hostile script on three small pages.
- A false link made of true words, such as crediting a result to the wrong project.
- Generalisation. The postings, the labels and the code share an author, including the held-out and fresh ones.
- Professions outside software and marketing. The skill catalog is mostly software and AI, so other profiles depend more on exact wording and good matches are missed.
- Real employer sites. No stage opens one.

More detail on the data is in the [harness README](../evals/README.md).
