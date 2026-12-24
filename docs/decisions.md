# Decisions

Each entry says what I chose, why, what I rejected and what it costs. The first fifteen keep their numbers, and I note where a later decision replaced one.

## 1. A local app with one model provider

**What:** WorkCopilot runs on the owner's computer and uses NVIDIA Build. A larger model writes résumés and letters and a smaller one reads postings ([comparison](evaluation.md#which-model-does-what)). Each call goes to its role's model and no other: if that model is unavailable, the step fails and says so.
**Why:** Tuning three providers tripled the checks and improved none of them. NVIDIA was the one that read a full résumé reliably.
**Rejected:** A local Ollama model, because it dropped education and credentials. Groq's free tier, because a long résumé exceeded its per-minute limit.
**Costs:** Work history leaves the machine, and one service can stop a run.

## 2. Ports and adapters, without a framework

**What:** Rules in plain Python, narrow protocols, and one file that wires everything.
**Why:** I can test eligibility without a model, a database or Chrome.
**Rejected:** An ORM, a dependency-injection framework and global objects, because they hide what is connected to what.
**Costs:** More files, and explicit wiring to maintain.

## 3. Code decides, a model reads and writes

**What:** Search, eligibility, ranking, legal answers and the order of steps are code. A model reads postings and the résumé, and writes text. It has no tools.
**Why:** Form layouts vary too much for rules alone, but the high-stakes parts have to be repeatable.
**Rejected:** One agent running the whole process. It is hard to predict, hard to test and open to injected text.
**Costs:** The person fills in more fields.

## 4. LangGraph for the run, nothing saved

**What:** The run is one LangGraph graph of seven steps with two interrupts, its state held in memory. Recorded outcomes are all that recovery needs.
**Why:** The two stops for a person and the routes between steps are easy to see and to test. Form pages hold personal text that should not reach disk.
**Rejected:** A second graph in which a model chose tools to fill forms. It cost many calls for questions that belong to the person or to one writing call.
**Costs:** A crash in the middle of a round starts that posting again, unless it was already handed to the person.

## 5. Patchright, and a window only for the person

**What:** Forms are filled in the owner's installed Chrome. Patchright drives it.
**Why:** Patchright is a fork of Playwright known for making automation harder to detect. I moved to it because sites rejected a CAPTCHA even when a person had solved it in a Playwright window. I use it so the person's own answer counts, not to avoid the question.
**Rules that go with it:** The app never solves or skips a CAPTCHA. When a job board refuses a request, the app records that and does not try another way in. The person reviews the form and clicks Submit.
**Rejected:** Standard Playwright, for the reason above. A window that stays in the background: on macOS Chrome came to the front at every start, also when its window was minimized right away.
**Costs:** The tool lowers a signal that sites use, and some site owners may object to that whatever my intent is. It is also one more project to depend on, and it needs Chrome.
*Changed on 2026-12-24:* I had rejected a hidden browser, because the person could not see what is sent. But the visible window took the screen at every job. Now the form is filled in a Chrome without a window. When the person is needed, that one closes and the form is filled again, with the same answers, in a window they can use. Costs: such a form is loaded and the résumé attached twice, and a site can tell that the first Chrome has no window. The app does not hide that, so some sites may ask for a human check more often. With auto submit on, a form that needs nothing from the person is sent without being seen.

## 6. Split the posting, keep its exact words

**What:** Code splits a posting into sections before one model call; a broken or empty answer is asked for once more, then the posting is skipped with the reason. Each returned requirement must match a line in the source. A catalog skill named on a required line is required even when the answer leaves it out or files it as preferred, unless the line is worded softly (helpful, ideally, optional). Results are cached by text and prompt version.
**Why:** Most of a posting is not about requirements, and a model can invent one.
**Rejected:** Sending the raw page, and one call per section.
**Costs:** A heading the splitter does not know can hide requirements. The first evaluation found exactly that.

*Changed on 2026-12-23, later:* the model gets the whole posting in one request, without the lines that address a model. Code no longer splits it, adds skills or caches the answer. It still drops every line that is not in the posting.

## 7. Hard limits first, then coverage

**What:** Country, sponsorship, clearance and years are checked first. Then at least 60% of required skill groups must be met. "A, B or C" counts as one group, and a skill counts once however it is spelled; ways of working (code review, design, human in the loop) are not counted. Countries are the ones the model reads plus the one the board's location names and any the description heads a pay range with; a posting that plainly limits who may take it ("must be authorized to work in", "open only to candidates in") is open in those countries only, whatever the board says. Before the model, a pre-screen on catalog names drops only a clear mismatch (under a third of three or more skills), because that word list is noisier than the model's reading. A posting with no readable required skills is set aside, unless it says itself that none are needed. A master's or PhD listed among the qualifications counts as required, unless the line also accepts a bachelor's.
**Why:** A flat skill percentage punished people for not knowing every alternative.
**Rejected:** Fuzzy text similarity, and a weighted score that ranked worse on test cases.
**Costs:** The skill catalog needs upkeep. It ships about 360 names (`skills/domain/catalog.txt`), mostly software and AI with a smaller set for marketing, design, support, finance and operations. Outside those, only exact wording counts. A held skill also answers the general skill it is an instance of (PyTorch answers machine learning, never the reverse): `>` links hold everywhere, `^` links only decide which jobs are offered and are never given to the résumé, the letter or the truth check. A required line that names no listed skill is reported as "could not check" and never counts as covered.

*Changed on 2026-12-23, later:* the catalog and the pre-screen are gone. For each required skill the model quotes the words of the profile that show it, and code counts the skill only when those words are there. Country, sponsorship and clearance are still compared in code with my own answers. A job that requires a citizenship is always skipped. *Why:* one request replaced about a thousand lines and works outside software too. *Cost:* the reading can differ from day to day.

## 8. Every bullet cites a fact

**What:** The model writes the summary, bullets and letter. Code prints names, employers, titles, dates, the projects and the skills it chose: first the ones the posting asks for, then the ones the printed jobs and projects show, at most 30 in five lines. A phrase that is not a skill name, or that repeats a shorter one, is not printed. When the résumé would not fit one page, code leaves out lines in a fixed order before it is shown: coursework and project lines first, then lines of the older jobs. What the person reads is what the PDF holds, and the text is never smaller than 9.5 points. A bullet that says more than its fact loses the unsupported ending or is left out. A summary with no true sentence is left out too.
**Why:** A résumé with one invented fact is worse than a plain one.
**Rejected:** Letting the model produce the whole document, or sending flagged text with a warning.
**Costs:** True sentences are sometimes dropped, and the result can read plainly.

## 9. Three kinds of form field

**What:** Legal and identity fields: profile or person only. Open writing: a model with a redacted résumé. Everything else: an exact rule from a confirmed fact, or the person.
**Why:** A guess in a legal field is a false statement in someone's name.
**Rejected:** One prompt that asks the model to be careful.
**Costs:** More fields for the person to fill in.

*Changed on 2026-12-23, later:* a model may now also decide required choices that are not sensitive, then also answer from confirmed legal facts and agree to statements. See decisions 29 and 30.

## 10. Outcomes are added, never rewritten

**What:** Every result is a new record with the versions that produced it.
**Why:** When the matcher or the profile improves, old skips can be judged again. Applied postings stay applied.
**Rejected:** One permanent status per posting.
**Costs:** The history grows.

## 11. Check the profile before anything else

**What:** The owner confirms the facts before matching or writing.
**Why:** One duplicated job changes eligibility and every document after it.
**Rejected:** Starting straight from what the model read.
**Costs:** A setup step before the first result.

## 12. No replayed answers as proof of quality

**What:** I removed seven suites that replayed stored model answers. Tests cover rules; live runs cover quality.
**Why:** The replays scored perfectly while the real model failed.
**Rejected:** Keeping them as a dashboard.
**Costs:** Quality checks need a key and time, and vary between runs.

## 13. One reading of a résumé

**What:** One call per part (work, projects, the rest), side by side. Code reads "Category: a, b, c" skill lines itself and leaves them out of the request. Each part has one retry: for a broken answer, or for what the answer left out, where each missed entry is asked for on its own and the answers are joined. A bad value costs that value, or the one entry that cannot do without it. Every value is checked against its own entry's lines, and code reads the name and contacts. Volunteer and leadership entries are stored as projects, not jobs. There is no role scanner and no code that fills in what the model left out.
**Why:** A guess is printed as the person's fact, and a volunteer entry counted as a job inflates years of experience.
**Rejected:** Repair steps after the model, and a partial profile built from role lines when the model fails.
**Costs:** A part whose answer is broken twice stops the load. Up to one more request per missed entry. A date or bullet the model leaves out stays missing; `unplaced_lines` lists the lines that reached no entry.

*Changed on 2026-12-23, later:* code does copy the lines of a job when the model returned fewer than the résumé has. They are the person's own words, so nothing is guessed. A second request is limited to 2,048 tokens and 30 seconds.

*Changed on 2026-12-23, last:* the whole résumé is one request, and a broken answer is asked for once more. Code keeps only what the résumé says and fills in nothing. *Why:* a stronger model reads ten of ten résumés well without the help. *Cost:* a line the model leaves out is lost.

*Changed on 2026-12-23:* this replaced at most five calls with a role-scanner fallback.

## 14. One automatic loop over public Greenhouse boards

**What:** The search comes from the profile and covers a shipped catalog of 294 boards. The loop runs in small rounds until nothing is left.
**Why:** Five typed boards and a typed title found too little.
**Rejected:** Discovering boards through search engines, and one endless run whose state keeps growing.
**Costs:** Jobs elsewhere are missed. A job posted during a search is found by the next one.

*Changed on 2026-12-22:* the first plan had no document approval and offered an automatic Submit. Decisions 16 and 17 replaced both.

*Changed on 2026-12-23:* a model proposes the titles and level to search for, and up to three wider sets when a search runs dry. Each board is read once per search, because reading all of them every round ended in HTTP 429. When the ideas run out, code searches once more by the titles and skills on the résumé: on my own search the model's titles found nothing while 21 suitable jobs were still open. Without a typed place, offices outside my province are left out.

## 15. Remove what v1 does not use

**What:** The Indeed search and the old search commands are gone. Paused features stay frozen.
**Why:** A smaller program is easier to check and to explain.
**Rejected:** Keeping a second search path just in case.
**Costs:** Runs started by the old search cannot be resumed.

## 16. The person clicks Submit

**What:** No command clicks Submit. The app fills the form, waits, and records the application when a new confirmation appears or the person says so.
**Why:** It is the one step that cannot be undone, and it carries their name.
**Rejected:** An automatic mode, even as an option. It would save one click and remove the last check.
**Costs:** Somebody has to be there. The app cannot apply overnight.
*Changed on 2026-12-24:* there are two switches now, one to skip reading the documents and one for auto submit. Auto submit is what I had rejected here. It is off at every start, clicks once, and stops for me when an answer is missing or only assumed, when a CAPTCHA shows, or when the site does not confirm. *What it costs:* with it on, nobody reads the model's answers before they are sent, several applications can go to one company, and agreements in the form are accepted in my name.

## 17. The person approves each résumé and letter

**What:** The automatic run stops at every document pair. If a document still fails its check after one rewrite, there is nothing to approve and the job is skipped.
**Why:** The gate checks facts. It cannot judge tone or emphasis.
**Rejected:** Sending whatever passed the gate.
**Costs:** One more stop for each posting.

## 18. Withhold first, then guard

**What:** Code removes contact details before a request is built. A guard on every model port then masks known identifiers, as a second layer.
**Why:** The first evaluation found 30 identifiers in outgoing requests, even though a scrubber was already there.
**Rejected:** The scrubber alone. A guard alone, because then every leak depends on one pattern.
**Costs:** The name code found has to be checked on the page, because a wrong one leaves the real one in. The guard can mask an employer that shares the owner's surname.

## 19. Graders in code, not a model as judge

**What:** Plain functions grade the evaluation, with pass marks in one file.
**Why:** They give the same answer twice, and I can see why something failed.
**Rejected:** Asking a model to score letters.
**Costs:** Nothing measures style or persuasion.

## 20. Remove what is untrue, rewrite once, then skip

**What:** Code writes the letter's opening and closing. In between, a sentence stays only if one confirmed entry of the profile says all of it. An unsupported ending is cut, any other unsupported sentence is dropped, and nothing is put in its place. A sentence that names no employer gets one in front ("At Acme, I ...") when the facts of one job or project, and no other, say all of it. "This work cut costs" stays only if the fact told just before says so. A letter goes back to the model once, with the reasons, when it is under 60 words or has fewer than two sentences that retell a fact, one of them naming its employer or project. After that rewrite the two sentences are enough; without them the job is skipped. A job left without a usable bullet prints the person's own lines word for word, and the review says so. Facts that say what was not done are not given to the model.
**Why:** Code used to fill the gaps with profile lines and "You ask for X:". That was true, but it read like a list, and at MongoDB it wrote "You ask for MongoDB:".
**Rejected:** Offering the full résumé or no letter instead, which hides that the writing failed. Skipping a job for one bad bullet, because the other lines are still true.
**Costs:** Some jobs are skipped that used to go ahead, and a résumé can have fewer bullets or no summary. The check reads words and a few patterns (numbers with what they count, helped against did, present against past, unfinished studies), so a false sentence made only of one entry's words can pass it. The low minimum means length is no evidence of quality.

## 21. Open Greenhouse's embedded form

**What:** When a posting links to the employer's own site, the app opens Greenhouse's embedded form for the same board and posting. Any other address is refused.
**Why:** Those employers' hosted job pages redirect away, so the form could not be reached.
**Rejected:** Following links to arbitrary employer sites.
**Costs:** It depends on a Greenhouse address format that could change.

## 22. A local page on the standard library

**What:** The browser page uses Python's own HTTP server and plain HTML, CSS and JavaScript.
**Why:** People who do not use a terminal need a way in. One local user does not need a web framework or a build step.
**Rejected:** A hosted service, because it would hold other people's résumés. A desktop shell, because of its size.
**Costs:** I wrote the request checks myself: loopback only, a token per launch, and host and origin checks. Each has a test.

## 23. A CAPTCHA is never bypassed

**What:** A check on a filled form is listed at the Submit stop, and the person passes it there. If a check hides the form itself, the job is skipped with that reason.
**Why:** The site is asking for a human, and the answer should come from one.
**Rejected:** Solving services, and switching browsers to avoid the check.
**Costs:** Jobs behind an early check are lost.

*Changed on 2026-12-23:* the run used to pause for up to 15 minutes.

## 24. The owner sees the exact lines before they are sent

**What:** Code sorts each résumé line into work or not work. Before the first model call the page counts both lists, opens them on request, and lets the owner hold back more. Later requests are built only from approved lines.
**Why:** Pattern matching kept missing things: a contact block at the bottom, a referee, a street taken for a city. An independent check then found that held-back lines came back through the stored profile, because code had read the whole résumé a second time.
**Rejected:** Better patterns alone. Sending the full résumé after masking.
**Costs:** On ten résumés the filter was not tuned on, it kept 78% of work lines, and the rest never reach the documents. Nursing and warehouse résumés did worst.

*Changed on 2026-12-23:* the lists are folded. A kept line can be sent with a tick, unless it holds a contact, an identifier, a name or something about health, religion, family, ethnicity or a criminal record, or stands right beside a contact. Code refuses those whatever the page asks.

## 25. A model writes only questions that code recognises as open

**What:** A model may draft an answer only when code recognises an English free-text question about work, motivation or experience. Every other question is answered by an exact rule from a confirmed fact, or goes to the owner. The writer is only ever given those questions.
**Why:** The first version listed sensitive topics and let the model take the rest. An attack with 105 new wordings found 24 legal or personal questions that the list had missed, some in French and Spanish.
**Rejected:** A longer list of forbidden words, because each attack found new wordings.
**Costs:** The owner answers more: 16 questions instead of 13 on the three test forms, and 7 of 20 ordinary open questions.

*Changed on 2026-12-23:* replaced by decision 29 for required fields. The list of topics no model may see stays.

## 26. A larger model writes, a smaller one reads

**What:** A 120B model writes documents. The 30B model reads postings.
**Why:** In a blind comparison the 120B letters ranked first on all five postings and needed less repair, at about five seconds each. When reading postings it missed the required years on 3 of 14, and the smaller one missed none.
**Rejected:** The 550B model, whose drafts had the most unsupported wording. One model for everything.
**Costs:** One run per writer, ranked by a model rather than a recruiter. Two models to keep an eye on.

## 27. The red line is Submit

**What:** The page has one ground, one typeface and one red line. Each job is a blade drawn from the run's own events. It gets longer and wider as the job moves on, and crosses the line only when the owner has sent it. Anything the owner must read closely sits on a pale page.
**Why:** The first page looked like any admin panel and said nothing about how the app works. The line shows its main rule at a glance: the app prepares, the person sends. The wording is now how people talk.
**Rejected:** Cards, counters, icons and status colours. A light theme next to the dark one.
**Costs:** The typeface has old-style figures, so a 1 or 0 in a phone number takes a second look. Errors have no colour of their own, because red belongs to the line.

## 28. No questions during a run, two stops per job

**What:** The page takes the key, the résumé, the contacts and two legal answers. Then nothing is asked until a job is ready: once to approve the documents, once to press Submit. What the app cannot answer stays empty and is listed at Submit.
**Why:** Questions, pauses and lists of jobs set aside kept interrupting. The person is at the form anyway when it is time to submit, so that is where the rest belongs.
**Rejected:** Asking at the end of each round, remembering answers between employers, and the terminal commands `load` and `auto`, which needed the same screens a second time.
**Costs:** Current pay or notice period is typed on every form that asks. A job in a country without an answer is skipped. There is no list to bring a skipped job back.

*Changed on 2026-12-23, later:* most required fields are now filled, and the page lists what a model decided. The two legal questions are gone, see decision 32.

## 29. One request for the fields code cannot fill

**What:** Code fills what the profile says. The other required fields of a page go to a model in one request, and code types the answers. The small model picks options; the larger one takes the request when something has to be written. An option that is not on the list is refused. Every answer a model gave is listed before Submit. Legal status, signatures, health, origin, education and links are never asked.
Code answers "No" when a form asks whether I worked at the company, and the résumé does not say so. Relatives, outside business and public office are always "No". Company news and an office in my own city get "Yes". So does "I have read your privacy policy", because I asked for it; the policy itself is not read by anyone unless I open it. Arbitration, "I certify", background checks and signatures stay with me. A pay question gets the top of the range the posting gives for my country; without one, the small model estimates the median for the role and the city. What I earn now stays with me. These answers are listed before Submit too. An office is picked by the small model in the same request, which holds my city whenever a question is about a place. Where I live is never a guess: code answers it or I do. "Unrestricted right to work" and "for any employer" are read as "allowed to work, no sponsorship needed" and listed too.
**Why:** On real forms too much was left to the person. Most of it was simple: a choice from four options.
**Rejected:** A rule for every new question, because each employer words them differently. One request per field, because it is slower and fails more often.
**Costs:** A model can now pick wrongly on a real form, also on an optional consent such as being contacted by text message. The person has to read the list. The estimated median is the model's memory, not market data. A "No" taken from silence is wrong when the résumé leaves something out, such as a relative or a business of my own, and "unrestricted" is wrong for someone whose permit limits hours or employers. An attack with 116 invented questions found 63 sensitive ones in unusual words that reached the model; those words are now on the list, but a rule by words can miss the next one.

*Changed on 2026-12-23, later:* consents, signatures and the right to work are now answered too, and "No" about a past job comes from a fact the model is given. See decision 30.

## 30. The model may agree, the owner removes

**What:** This is my rule now: the model fills in everything it can, and I remove what I disagree with. It gets facts from the profile (years of work, the right to work in the countries I confirmed, school, last job) and answers from them. It may tick consents, "I certify" and arbitration. Code types my name as a signature. Every answer is listed before Submit, what binds me comes first, and I can change it in Chrome. What cannot be listed stays empty. Code still refuses what the profile does not bear out, and never sends a question about a fact the profile does not hold.
**Why:** The rules by wording had grown to hundreds of lines, and each form had a new wording. Most of what I had to fill in was the same few statements.
**Rejected:** Letting the model answer everything. Without the facts and the checks it named the hiring company as my employer and made up a residence status. Also a parser for the posted pay range, about 45 lines: on the copies the model gave the top of the range 19 times out of 19.
**Costs:** I am bound by statements the model ticked. If I do not read the list, I certify answers I have not checked, and I may accept arbitration without noticing. Lists of tools can hold ones I never used. *Changed the same day:* the right to work is answered by code again, see decision 31.

## 31. Rules answer what the profile does not say

**What:** Code answers questions about legal status and terms, also when nothing is confirmed. Living in a country, or being its citizen, means the right to work there. Any other country means no right and a sponsor. No non-compete, an immediate start and "yes, contact my employer" are assumed unless the résumé says otherwise. The page has one new field, citizenship, and it may stay empty. No model sees these questions. Each such answer is listed before Submit as assumed. The [full table](responsible-ai.md#answers-that-follow-from-a-rule) has every rule.
**Why:** The same few questions stood empty on most forms, and the answer was nearly always the same.
**Rejected:** Letting the model answer them, because two answers on one form could contradict each other. Rules that fit only me: the app now takes the country, the currency and the dates from the profile. I test every rule on four invented people: one in Canada, one in the US, one who needs a sponsor, and one with a notice period and a non-compete.
**Costs:** The right to work is wrong for someone who lives in a country on a permit with limits and did not say so. City names without a country are known only for Canada and the US, and for the city you live in. Elsewhere a job is found when the board names the country.

## 32. The page does not ask about the right to work

**What:** The two questions about working in the country of residence are gone. The app assumes that a person may work where they live without a sponsor. The forms and the job filter use the same rule. A résumé that says "requires sponsorship" wins over it, and so does an answer an older version saved.
**Why:** For most people the answer is the obvious one, and every question before the first search costs patience.
**Rejected:** Keeping the question for safety. The assumed answer is already in the list before Submit.
**Costs:** Someone on a permit with limits gets a wrong "Yes", and wrong "No" about a sponsor, on every form until they notice the list or say it in the résumé. This is a known gap, and a proper rule is planned. An answer saved by an older version cannot be changed on the page any more. The search covers only the country of residence and of citizenship.
