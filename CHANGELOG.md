# Changelog

This is my diary of the project: what changed and why. Newest first. The longer reasoning is in [decisions](docs/decisions.md), and open defects are in [known issues](docs/known-issues.md).

## 2026-12-24: the first applications sent with the short version

I sent three: one to Tailscale and two to Affirm. The app filled the forms and I pressed Submit each time. It noticed all three by the confirmation page.

- **The skill my work names most always gets its line, and a line that is begun is filled up.** *Why:* the résumé for Tailscale listed only SQL as a language, and the one for an AI job at Asana listed none, although most of my work is in Python. Skills the job asked for took all five lines. I first sorted every skill by how often my work names it, but that pushed the generative AI skills out of the résumé for Affirm.
- **Before I approve, the page says how many jobs at this company I already applied to.** *Why:* four of my applications went to Affirm, and nothing told me. It is a note, not a block.
- **The education part of a form is filled in.** *Why:* on a form at Asana my school and all four dates stayed empty. Code filled the dates only for a person with one school, and I have two. It now takes the latest one. My college is not in the list of that form, so code picks "Other", and the page says so.
- **Answers the form loses are typed again.** *Why:* on the same form the page listed my answers and then said the same questions had none. The answers given in the first seconds stayed and the later ones were gone. I think the site draws the form anew once the résumé has arrived. I saw it do that, but I have not caught it losing an answer.
- **My résumé can be a PDF, a Word file (.docx) or a text file (.txt or .md).** *Why:* a résumé is often kept in Word, and the page took only a PDF. Code reads the Word file itself, without a new dependency. The window that picks the file no longer hides other types, because it kept me from picking anything but a PDF. The tailored résumé and the letter are still PDFs only.
- **Two switches let a run go on without me.** One uses the documents without showing them, the other presses Submit. Both are off at every start, and with both on it stops only when it has to. *Why:* I want to be able to let it run. I had decided against auto submit, and [decision 16](docs/decisions.md#16-the-person-clicks-submit) says what changed and what it costs. The first real one, to MongoDB, went out that way, and the site confirmed it.
- **Chrome stays out of my way until I am needed.** The form is filled in a Chrome without a window. If I have to look at it, it opens in a normal window, filled with the same answers. *Why:* a window came to the front at every job. *What it costs:* a form I have to see is loaded twice, and a site can tell that the first Chrome has no window.
- **The résumés and letters of a search are deleted when it ends.** *Why:* I do not want copies to pile up. *What it costs:* afterwards I cannot look up what I sent, unless I saved the PDF.
- **The README shows the app as it is now.** A short animation of a run replaces the picture that was cut at the bottom, and all page pictures are new. Several documents still said that code never presses Submit; I corrected them. The page also said "You've sent three" when auto submit had sent them. Now it says "Three went out".
- **Code finds my name in the résumé, and I check it once.** It stands on the check screen, next to the lines that would be sent. The page asks for it only when code finds none. *Why:* I had to type it, and then I saw it again one screen later. *What it costs:* code can get a name wrong, and then the real one stays in the lines unless I correct it there.
- **I removed what a run never uses.** 13 of the 16 tables in the database, two fields left from older versions, one direct dependency, two install groups, old evaluation files and a test file nothing opened. *How I looked:* I recorded which lines the end-to-end tests run, then checked every name, table and file that was left. *What it costs:* the first start deletes the old rows in those tables. The profile and the application history stay.

## 2026-12-24: what the first run of the short version showed

I ran it on my own résumé. Three of 20 postings got documents, and only one fitted me. I sent none.

- **Answers were lost on a form with an "are you human" check.** The check appears a few seconds after the page opens, and from then on the app forgot the options of every dropdown. It now keeps what it read before. It still never touches the check.
- **A form request that finds NVIDIA busy is sent once more.** Before, all its fields stayed empty, and the page wrongly said that my profile has no answer.
- **A skill counts as required only when a line of the posting names it.** The model copied skills from my résumé into the list of what the job asks for, so a security job looked like a match.
- **Years in machine learning, security, mobile or DevOps count only jobs with that in the title.** Code adds them up. The model counted every job.
- **A résumé is filled up to one page.** Before, every job was cut to the same number of lines, which left one line each. Now the longest entry gives up a line first.
- **A line of place and dates is no job title and no city.** An activity without a role is shown under projects and adds no years of work.
- **On copies of 300 forms, 194 had no required field left empty.** It was 177. That run was before the fixes above. [The numbers](docs/evaluation.md#copies-of-300-real-forms).
- **"First-generation professional" is declined, not guessed.** The model had made up a "No".
- **The first documents come after about a minute.** The app reads for 30 seconds, then writes for the best posting so far. The rest is read in the next round. *What it costs:* a better posting may come second. [The times](docs/runbook.md#the-limit-of-the-free-key).
- **There is one way to start the app: `start-workcopilot.sh`.** The double-click files call it, and `python -m job_automation` opens the same page. The extra word `web` is gone. *Why:* I started an old copy with its terminal menu by mistake and got no jobs.
- **Opening the bare address of the page now says what to do.** Before, it showed a line of code. The check itself is the same: only the browser that used the private link gets in.
- **The link to a project stands beside that project, not in the header.** It opens on a click. *Why:* the app hides such a link from the model, because it holds my account name, so the project lost it. Code now finds the project by the name in the address or by the lines around it.
- **The header of the résumé and the letter names each account once.** *Why:* the text and the PDF can write one link in two ways, such as `ca.linkedin.com` and `linkedin.com`, or with a tracking tail. A profile saved earlier is printed right too.
- **A job scored below 50 of 100 is skipped.** *Why:* a job with a score of 0 came first in a test search. On my labelled postings every job that fits got 75 or more.
- **Eight postings are read at once, not three.** With six, 18 public postings already took 54 seconds instead of 93. *Why:* the short version asks for more text about each posting, so one takes about three times as long as before.
- **I tried shorter answers and dropped them.** The model gave line numbers and code put in the lines. One posting then took 4 to 7 seconds less, but on my labelled postings the model found 64% to 81% of the required skills instead of 88%. A job would look like a better match than it is.
- **The docs now say that the free NVIDIA key limits the speed.** See [what to expect](docs/runbook.md#the-limit-of-the-free-key).

## 2026-12-23: no question about the right to work

- **The page no longer asks if I may work in my country, or if I need a sponsor.** The app assumes yes and no. The forms and the job filter use the same rule, and the answer is still marked as assumed before Submit. *Why:* for most people the answer is the obvious one. *Risk:* a person on a limited permit who does not say so gets a wrong answer. On copies of 300 forms that was 236 forms. See [decision 32](docs/decisions.md#32-the-page-does-not-ask-about-the-right-to-work).
- **A résumé that says "requires sponsorship" is believed.** The line stays on this computer. Before, such a line could be sent.
- **"How did you hear about us" is answered by code,** from where the app found the job. When no option is true, the field stays empty.
- **A form that takes any profile link gets one I have.** The page says when the résumé has no LinkedIn link, because many forms ask for it.
- **Some refusals were wrong and are gone:** consents about what the company does, an option with a link in it, and "Yes" to a question about the pay range.
- **The model is told my time zone.** Before, it said that a person in Toronto is not in Eastern Time.
- **The app has 6,216 lines of code.** It was 6,197.

## 2026-12-23: rules for what the profile does not say

- **Code answers questions about legal status and terms by fixed rules.** Examples: no right to work in a country I did not confirm, no non-compete, a start at once. Each such answer is marked "assumed, not confirmed" in the list before Submit. No model sees these questions any more. *Why:* they stood empty on most forms. *Risk:* a rule can be wrong for a person who forgets to say something. See [the rules](docs/responsible-ai.md#answers-that-follow-from-a-rule) and [decision 31](docs/decisions.md#31-rules-answer-what-the-profile-does-not-say).
- **The page asks for citizenship. It may stay empty.** Code reads it from the résumé only when it is stated. It stays on this computer.
- **The app no longer assumes that everybody lives in Canada.** The search country, the currency, US cities and the notice period follow the profile. I test each rule on four invented people.
- **Fixed on the way:** "Are you able to work two weekends a month?" was read as a question about the right to work. Missouri ("MO") was picked as Montana. Iran, Syria and North Korea were not recognised in lists of countries. Georgia the state was read as Georgia the country. A model gave a person in Texas the province of Ontario.
- **On copies of 300 real forms, 177 now have no required field left empty.** It was 102. [The numbers](docs/evaluation.md#copies-of-300-real-forms).
- **The app is over my limit again:** 6,197 lines of code instead of 5,998.

## 2026-12-23: the model answers from facts, and may agree for me

- **The model gets a list of facts from my profile:** years of work, the right to work, school, last job. It answers from these. Code no longer keeps a list of legal question forms. The page now says that my right to work is sent with a form.
- **The model may tick consents, "I certify" and arbitration, and code types my name as a signature.** Every such answer comes first in the list I check before Submit. *Why:* I decided to remove what I disagree with instead of filling in everything myself. *Risk:* I am bound by a statement I may only have skimmed. See [decision 30](docs/decisions.md#30-the-model-may-agree-the-owner-removes).
- **Code refuses what the profile does not bear out:** a wrong answer about the right to work, a past job at the hiring company, more years than I have worked.
- **Questions about facts the profile does not hold are never sent.** Citizenship, work in a country I did not confirm, a non-compete, the month I can start, GPA, contact with my employer and the I-9 stay empty. *Why:* the model made some of them up.
- **I tried it on copies of 300 real forms with an invented person.** It typed the hiring company as a past employer on 22 of them. That is fixed. It still ticks skills nobody claimed in "select all that apply" lists. [The numbers](docs/evaluation.md#copies-of-300-real-forms).

## 2026-12-23: half the code, and the model decides more

- **The app went from 12,742 to 5,998 lines of code.** *Why:* I want to be able to read all of it. What went and what it costs is in [the cleanup](docs/cleanup.md).
- **One request reads a posting and compares it with my profile.** It quotes the words that show each skill, and code checks that they are there. The skill catalog is gone. *Why:* the catalog knew software and little else, and it needed upkeep.
- **One request reads a résumé.** *Why:* the stronger model does not need the parts, retries and repairs the small one did.
- **The page asks for the name, city and country once.** *Why:* guessing them took hundreds of lines and was sometimes wrong.
- **The model answers more form questions, pay among them.** Every answer is still listed before Submit. Identity, health and current pay are still never the model's.
- **The rewrite buttons, stored documents, the run diary and `reset` are gone.** *Why:* I did not use them.
- **Résumés are read from PDF only, also in code.** *Why:* the page never took a Word file.

## 2026-12-23: the first real form

- **The model plans the search.** It reads titles, months, education and skills, without names or employers, and returns the titles to look for and a level. When a search runs dry it is asked again for wider ones, three times at most. *Why:* fixed title rules missed jobs, and widening them by hand never ends.
- **One request decides the fields code left empty.** Options go to the light model, anything to write goes to the stronger one, and an answer that is not one of the options is not typed. The page lists every answer the model gave. *Why:* less code than a rule per question. The law, pay, consent, identity, origin and health are still never the model's.
- **School, degree, current job and work country come from the profile.** A school or degree the list lacks becomes "Other". *Why:* a model picked a university the candidate never attended from the first hundred names of a long list.
- **"Education & certifications" opens the education section.** *Why:* the joined heading was not recognised, so the school was lost from the profile and from every résumé written from it.
- **Sensitive questions in unusual words stay with me.** *Why:* I tried 116 invented questions, and 63 that only I should answer (a police record, limits on a permit, age, pay) could reach the model.
- **"Production mindset" is not a missing skill.** *Why:* praise and whole sentences from chatty postings counted against me, so jobs were skipped.
- **Joining a company's talent community or newsletter is answered "Yes", and so is working from an office in my own city, also when the form does not require it.** *Why:* a real form left both to me: "career-related" was read as a question about relatives, and optional questions were skipped.
- **Offices in another province are left out of the search.** Remote jobs, offices in my province and jobs that name no city stay. *Why:* I live in Toronto and was offered an office in Vancouver.
- **The job site's name is typed only where a form asks how I heard about the job.** *Why:* "what you're excited to learn about rendering" in an essay question was taken for that, and got the word "Greenhouse".
- **Postal code and street address come from the profile.** *Why:* they were there, but the forms left them to me.
- **Four more kinds of field fill themselves:** a policy with one box to tick, "former employee of" another company, a pay question that starts with a long explanation, and "rate yourself in these areas", where the areas stand below the question. *Why:* one real form left all four to me. The box had lost its heading, and "not limited to" was read as "not".
- **A posted range that includes bonuses now counts.** *Why:* it was the only range in the posting, and without it a model would have guessed a lower one.
- **The search looks once more by the résumé before it gives up.** *Why:* it said "no matching jobs left" while 21 were open. The model had proposed narrow titles such as "backend developer", and "Backend Engineer" or "Data Scientist" did not match them.
- **"I have read your privacy policy" is agreed to in code and listed before Submit.** *Why:* I want required fields filled without me. Arbitration, "I certify", background checks and signatures still wait for me.
- **More required fields fill themselves:** a parent company I never worked at, a list headed "Work Authorization", "I already live nearby", where I will work from. Long "tell us about" questions go to the model. *Why:* on 43 real forms 24 required questions were still mine; now 17 of 336 are.
- **Restrictions from an earlier employer are never guessed by the model.** *Why:* it answered "No" to a question about something it cannot know.
- **"Are you located in the country you are applying for?" is answered from the profile.** *Why:* the word "country" kept it from the model, and code did not know the question.
- **I read the public questions of 43 real forms and closed the gaps.** More wordings about the right to work and sponsorship are answered from my two answers. The model is told my home city for any question about a place, not only an office. The US I-9 check stays with me. *Why:* I was finding such questions one form at a time.
- **"What is your current location?" is answered by code and never by a model.** "Canada (outside of Quebec)" now counts as Canada for someone in Ontario. *Why:* a model that was not told where I live picked "United States".
- **A long sponsorship question with a list of examples is answered from the profile,** and shown to me before Submit. *Why:* a real form left it to me.
- **"Do you have the unrestricted right to work?" is "Yes" when I may work there and need no sponsorship,** and shown to me before Submit. *Why:* a real form left it to me although both answers were known.
- **Salary expectations are answered with the top of the range posted for my country.** Without a range the small model estimates the median for the role and the city. *Why:* the form left them to me although the posting had the answer.
- **A form that redraws itself while loading still gets the résumé.** *Why:* one real form was given up on.
- **"Have you worked here?", relatives, outside business and public office are answered "No" when the résumé does not say otherwise,** and shown to me before Submit. *Why:* a real form left all of them to me.
- **The office nearest to my city is picked.** *Why:* the model did not know where I live and took the first office of the list.
- **The header names GitHub once.** *Why:* my repositories stood beside the profile they belong to, so the same site was there three times.
- **The end of a "Technologies" line is no longer a bullet,** and a letter does not open with "I also". *Why:* both came out of a real résumé with long lines.
- **Two kinds of forms open that were skipped.** *Why:* Greenhouse moved its old address to a new one, and the app took that for another site; a "Postal/Zip Code" box was taken for a sign-in code.
- **One list to check before Submit.** It names what the model answered, optional consents included, and anything the profile cannot answer. *Why:* an "empty fields" list was homework; this is a review.
- **Each profile link is written once in the header.** *Why:* the text and the PDF's own links both carried it.
- **Every line of a job is kept.** Code copies the bullets the model left out. *Why:* a real résumé lost five of the six lines about the current job, and the documents written from it were thin.
- **Each job board is read once per search.** *Why:* reading all of them every round ended in "too many requests" and an early stop.
- **"2+ years as a machine learning engineer" counts only that kind of job.** *Why:* general software years let through roles that were not a fit.
- **A link in a PDF is listed once,** also on the page that shows what is sent.
- **Reading postings side by side no longer fails now and then.** *Why:* a check of SQLite's side files met one that was just being deleted.
- **Pronouns are declined where a form offers that.** *Why:* the first real form required them, and nothing should be guessed from a name.
- **"I didn't send this one" counts at once.** *Why:* the app finished looking at the form first, which takes seconds on a real page. Stop pressed meanwhile lost the answer.

## 2026-12-23: less than half the code

- **The app went from 34,248 lines of Python to 15,539, and the tests from 14,953 to 10,908.** *Why:* most of it served cases v1 does not need. What went, what it costs and how I checked it: [the cleanup](docs/cleanup.md).

## 2026-12-23: a full live run, and what it found

- **I ran the finished app live, with an invented person and with my own résumé,** and replaced the old video and pictures. *Why:* the old ones showed an app that no longer exists. [The proof](docs/proof.md).
- **A form that also asks about another country leaves "do you need sponsorship?" to you.** *Why:* a Vancouver job used the form of its US jobs, and the Canadian answer could be false there.
- **"How did you hear about us?" is never answered with "Company website".** *Why:* the job came from a job board.
- **A profile checked by the older, weaker filter needs the résumé again.** Contacts and answers stay. *Why:* it may hold lines the new filter would keep back.

## 2026-12-23: more of what is personal stays here

- **Correcting your name on the check screen hides the lines again** before anything is sent. *Why:* the résumé went out hidden with the name code had guessed.
- **An unclear header asks for the name** instead of guessing, and a "Candidate:" label counts. *Why:* 15 of 108 test résumés got a wrong name without a question.
- **Short street forms, bracketed emails, ID, card and bank numbers, birth dates, personal sites and lookalike characters are recognised.** *Why:* a review with invented résumés sent them. Forms from countries the rules do not know still get through, so read the list.
- **A line about health, religion, family, ethnicity or a criminal record cannot be ticked to be sent.** *Why:* no job application needs it from here.
- **Every line that stays is listed,** and "Security clearance portal" no longer hides the lines after it. *Why:* they vanished without a word.

## 2026-12-23: two questions, then two stops per job

- **The page takes the key, the résumé, your contacts and two legal answers, and then asks nothing.** Each job stops twice: read the documents, press Submit. *Why:* questions, pauses and lists of jobs set aside kept interrupting.
- **What the app cannot answer stays empty and is listed at Submit.** Pay, notice period and consent are no longer asked for or remembered. *Why:* you are at the form anyway.
- **A CAPTCHA no longer pauses the run.** You pass it at Submit; if it hides the form, the job is skipped. *Why:* most of them are on the last page.
- **A job in a country you gave no answer for is skipped, with the reason.** *Why:* its form asks what only you can say.
- **A job that may have been sent never comes back,** and neither does a repost of it. The app used to ask. *Why:* a wrong answer meant applying twice.
- **`load`, `auto`, the terminal prompts and the "Put aside" list are gone.** What is left is the page and `reset`. *Why:* every screen existed twice.
- **The model no longer picks tools to fill a form.** Code fills it, and one call drafts the open questions. *Why:* it took up to ten calls per form.
- **Your résumé file is not stored any more,** and the skill list is read from the app instead of a copy in the database. *Why:* nothing needed them.
- **Your two legal answers fill more wordings,** such as "sponsorship to work for <employer> in Canada" and "the country you are applying to". Another country, a combined or a conditional question still stays empty. *Why:* a live form left a question empty that I had answered.
- **Three postings are read at once,** within the provider's limit per minute. *Why:* 20 postings took 80 seconds.
- **A work line that was kept back can be ticked and sent.** Contacts, identifiers and names cannot. *Why:* the filter holds back about a fifth of real work lines.
- **Résumé lines on the page show no list or bold marks.** *Why:* that is markup, not your words.
- **After a run the page says "Done" or "Stopped early".** *Why:* one ended with "stopping" on screen.

## 2026-12-23: any résumé fits its page

- **A long profile no longer skips the job.** The page is filled up to a line budget: the newest job gets the most lines, older ones fewer, and coursework and project lines go first. *Why:* a real five-page résumé with about 200 skills lost all four of its matching jobs.
- **The skills section is chosen for the posting,** at most 30 skills in five lines, without repeats or phrases. *Why:* it printed every stored skill.
- **Text is never smaller than 9.5 points,** and the page you read shows exactly the lines the PDF has. *Why:* the PDF used to drop lines that the preview still showed.
- **The letter names the employer when only one can be meant.** *Why:* most recorded letters were sent back only because no employer was named.
- **"This work cut costs by 39%" goes when the fact is about other work.** *Why:* it stood in two letters of a live run and was not true.
- **"Too long" and "a character the PDF can’t show" are two different reasons.**

## 2026-12-23: true documents or none

- **A job whose résumé or letter fails its check twice is skipped,** and the run says why. The full résumé and "no letter" are no longer offered instead. *Why:* a stand-in hid that the writing had failed.
- **Code no longer writes "You ask for X:" or fills gaps with profile lines.** *Why:* letters read like a list, and one told MongoDB "You ask for MongoDB:".
- **A line that says more than the profile is cut or left out, never replaced.** *Why:* the other lines are still true, so one bad bullet should not cost the job.

## 2026-12-23: a stricter check after an adversarial review

- **The check now looks at more than words:** what a number counts, "helped" against "did", past jobs told as current, unfinished studies, sibling tools (Python no longer backs Django) and characters a PDF cannot show. *Why:* a review got 181 of 821 invented claims past it. The same claims now pass 34 times.
- **A letter needs two sentences that retell your work, one naming the employer.** *Why:* a true letter that says nothing is not worth sending. More letters need their one rewrite because of it.
- **A job with no usable line shows your own words.** *Why:* you confirmed them, so nothing is invented, and an empty job looks worse.
- **Documents that cannot be printed cost that job, not the run.**

## 2026-12-22: simpler code, same app

- **I broke up every tangled function and removed code nothing used.** The app has 4% fewer lines and the tests 24% fewer. *Why:* 87 functions were too tangled to change safely. The numbers, and what I did not check, are in [the cleanup](docs/cleanup.md).
- **The hidden browser for reading job pages is gone.** *Why:* only sites the app no longer searches needed it.
- **An internal id no longer backs an invented number,** and it no longer reads as a phone number. *Why:* the id was in the text that claims are checked against, so its random digits counted as facts. Documents are written again under the stricter check.
- **An invisible null character in a résumé is removed first.** *Why:* it could crash the upload or hide a phone number from the first privacy check.
- **Two tests now guard against applying twice.** *Why:* the app did the right thing, but nothing would have noticed if it stopped.

## 2026-12-22: the page gets its own face

- **I redesigned the page around one red line.** Jobs are drawn from the run's own events, and only the ones you sent cross it. *Why:* it looked like a default admin page and hid the one rule that matters.
- **I rewrote the page and the run's messages the way people talk.** *Why:* "Tailoring failed its checks: using your master résumé" helps nobody.
- **Each job shows once in the list, with its latest news.** *Why:* the same job took up four lines.

## 2026-12-22: only what you approved is read, and an older profile is reviewed again

- **The profile is now built only from the lines you approved.** *Why:* code read the whole résumé again after the model answered, so a line I had held back could reach later requests.
- **If you loaded a résumé before this version, upload it again.** Every model call stops with `candidate:resume_review_required` until you do. Your contact details and your answers are kept; work history, projects, skills and education are read again, and the preview lists those entries first so you can re-enter your changes. *Why:* an older profile may hold lines you never saw.
- **Keeping a line back now also removes it from a profile you had already approved,** and the mark is remembered for the next load. Entries you typed yourself stay unless they hold such a line. *Why:* merging kept the old rows. Changes you made to entries read from the résumé can be replaced; the preview lists what goes.
- **A document written before your last résumé check is not rewritten from its old text;** both are written again from the profile. *Why:* the old text could still hold a line you had kept back.
- **A phone number beside a certificate or licence word is treated as a phone number.** *Why:* it was let through.
- **A released line has more identity numbers and split names masked,** and the preview says masking can miss some. *Why:* it promised more than it did.

## 2026-12-22: one command, a page for everyone, and measured safety

**Checked by a full live run**

- **I ran the whole path live against a stand-in for Greenhouse** and published [the results](docs/proof.md), with screenshots and a video. *Why:* offline tests had passed while the Start button on the page did nothing.
- **Start on the page now runs the real search,** and an empty title searches every title in the résumé. *Why:* the page and the loop had been built apart and did not fit together.
- **Radio groups and checkboxes are asked as one question, and the answer is applied.** *Why:* the answers were dropped, so those forms never reached Submit.
- **Addresses on streets such as "Crescent" or "Place" are recognised.** *Why:* they were not being removed.
- **An unconfirmed profile is reported at once.** *Why:* `auto` failed three rounds before giving up.
- **Ctrl-C ends a terminal review.** *Why:* it used to hang until Enter was pressed.
- **The page can skip a posting, offers simple rewrite buttons, and says when a rewrite changed nothing.** *Why:* the old text box collected comments the writer never read.

**The automatic run**

- **`auto` works through every matching posting.** It searches, writes, fills and moves on until nothing is left. *Why:* the old run stopped after a few postings, and I had to start it again.
- **It stops only for the person:** to approve documents, answer an open question, solve a CAPTCHA and click Submit. *Why:* these are the decisions nobody should make for someone else.
- **The app notices the person's own Submit** when a new confirmation appears. The posting is marked before they can click. *Why:* clicking Submit by hand used to end the run with an error, and a crash must not cause a second application.
- **Rate limits make the run wait.** An outage no longer uses up a posting's retries. *Why:* several runs had set good postings aside for good because a service was busy.
- **If tailoring fails its checks, the unchanged master résumé is offered,** clearly marked. *Why:* it is true, and better than losing the posting.
- **A daily limit of 10 submitted applications.** *Why:* employers should not be flooded.
- **The embedded Greenhouse form opens for employers with their own careers site.** *Why:* those forms could not be reached before.

**The search**

- **The search is built from the profile,** with no model call. *Why:* typing one title missed related jobs.
- **Location rules keep onsite, hybrid and region-wide remote postings.** *Why:* the old filter dropped most of them.
- **Postings already handled, or impossible to qualify for, leave before any model call.** *Why:* they cost time and money for nothing.

**The local page**

- **`web` and the double-click launchers.** *Why:* the app should not need a terminal.
- **It accepts requests from this computer only,** needs a new token at each start, and has no submit route. *Why:* it shows personal data, so other sites must not reach it.

**Privacy and forms**

- **The résumé's contact header is never sent.** Loading asks for the owner's name before the first call if it is uncertain. *Why:* the first evaluation found 30 identifiers in outgoing requests.
- **A guard masks known identifiers on every model connection.** *Why:* one missed pattern should not be enough to leak.
- **PDF header blocks are read apart.** *Why:* a name glued to an email address was hard to recognise.
- **Unknown legal answers stay with the person.** A model cannot set a checkbox or radio button. *Why:* defaults had answered for the owner, and a hostile model could tick an attestation.
- **A model cannot click a control that sends the application,** even through the sign-in tools. *Why:* a submit button can look like a sign-in button.

**Quality**

- **An evaluation harness** with fictional data, code graders and pass marks, later extended with held-out and fresh postings, repeated runs and an offline safety run in CI. *Why:* I wanted numbers from the live model, and a way to see when tuning only fits the examples.
- **Code repairs the letter before the gate reads it.** *Why:* drafts repeated themselves and commented on their own strengths.
- **The minimum letter length fell from 170 to 90, then 60 words.** *Why:* the old limit made short careers pad. It also makes the length check easier to pass, so I do not count that as better quality.
- **A sentence with a word no confirmed fact holds is replaced by the fact, or dropped.** *Why:* a new grader found such words in 61 of 155 sentences. The earlier check saw only numbers, tools and names.
- **A posting whose required skills cannot be read is tried once more, then set aside.** *Why:* an empty list counted as a perfect match.
- **"Essential" and "Desirable" are read as requirement headings.** *Why:* postings that use them lost their requirements.
- **Posting text is treated as data.** Lines addressed to a model are cut, and countries and sponsorship follow the posting's own words. *Why:* one planted instruction had changed a job's country.
- **Eleven old commands and unused packages removed.** *Why:* there should be one clear way to use the app.
- **Documentation rewritten,** the first baseline published, and the package renamed to `workcopilot`. *Why:* a reader should be able to check my claims, and three names for one project were confusing.

## 2026-12-19: Greenhouse only, NVIDIA only

- **A catalog of 294 public boards replaced a typed list of five.** Descriptions are downloaded only when needed. *Why:* five boards found too little, and most descriptions were never read.
- **The Indeed search was removed.** Old runs from it stop with a clear message. *Why:* a second search path doubled the code and kept a scraping dependency.
- **NVIDIA Build became the default provider;** Ollama and Groq were frozen. *Why:* I could tune one provider well or three badly.
- **A live check confirmed that one failing posting no longer ends a run.** *Why:* a forced timeout is repeatable, and waiting for a lucky failure is not.

## 2026-12-18: first bounded form runs

- **Up to three forms can be filled and stopped before Submit,** without touching the history. *Why:* I needed a safe way to test real forms.
- **One bad posting is set aside and the run continues.** *Why:* a single timeout used to end everything.
- **Names come only from the profile,** and invented links, emails and handles are refused. *Why:* a model will fill an empty box with something plausible.
- **The model fills only empty required fields.** *Why:* fewer model answers mean fewer mistakes.
- **The country of the résumé address is recorded as authorized without sponsorship.** The profile answer always wins. *Why:* without it, almost every form stopped at the same question.
- **An anonymised run diary.** *Why:* I can trace a failure from the record without exposing personal data.
- **Dropdown, upload and invisible reCAPTCHA fixes for Greenhouse.** *Why:* filled fields were read back as empty.

## 2026-12-17: reliable reading and bounded documents

- **Résumés are read section by section, within a fixed number of calls.** Leadership entries become projects. *Why:* one large request was cut off, and volunteer work counted as employment.
- **Document-only runs with a call limit for each posting.** *Why:* cost should be known before the run.
- **Bold marks are removed before the fact check.** *Why:* they could hide an unsupported claim and showed up in the PDF.
- **A failed answer records why it failed, never its text.** *Why:* I need the cause, not a copy of someone's résumé.

## 2026-12-16: retired the replay benchmarks

- **Seven replay suites, their charts and duplicate tests removed.** *Why:* they scored perfectly while the live model failed. This is the change that led to the evaluation harness.

## 2026-12-15: truthful documents

- **Planned and in-progress skills are kept out of the profile by code.** *Why:* the model kept promoting them to real skills.
- **Dates stay as precise as the person wrote them.** *Why:* résumés were claiming months nobody had given.
- **Letters may not invent a willingness to commute, or use the wrong month.** *Why:* both appeared in real drafts.
- **Year-only jobs count at their middle length.** *Why:* counting the shortest length rejected qualified people.
- **Sponsorship counts as refused only when the posting says so.** *Why:* the model reported refusals that were not there.
- **Runs continue across result pages, and stop when a form makes no progress.** *Why:* some runs ended early and others went round in circles.

## 2026-12-14: whole-page forms

- **All open fields of a page are answered in one call,** and each choice must exist on the page. *Why:* field-by-field calls were slow and returned options that did not exist.
- **Sign-in, email codes and a bounded tool loop,** with passwords behind handles. Now frozen. *Why:* some sites ask for an account, and a model should never see a password.
- **`--no-submit` and site filters.** *Why:* real forms could be tested without sending them.
- **Browser errors became short codes.** *Why:* the library's own messages could repeat a typed value.

## 2026-12-13: the document gate

- **A gate checks both documents before a form opens.** *Why:* an unsupported claim must not reach an employer.
- **"A, B or C" counts as one requirement.** *Why:* people were rejected for not knowing every alternative.
- **Requirements are kept word for word.** *Why:* paraphrased requirements could not be checked against the source.

## 2026-12-12: LangGraph and strict layers

- **The run became a LangGraph graph with saved state.** *Why:* a plain loop could not pause for a person or survive a restart.
- **Patchright replaced Playwright.** *Why:* the person must be able to finish a site's check in the visible window.
- **Import rules between layers became tests.** *Why:* a rule nobody checks does not last.

## 2026-12-10 to 2026-12-11: first full pipeline

- **Every résumé bullet must cite a numbered fact.** *Why:* it is the simplest check against invention.
- **Résumés are fitted to one page by code,** and model calls are traced without their text. *Why:* layout should be predictable, and logs should not hold personal data.

## 2026-12-06 to 2026-12-09: foundations

- **The profile, skill catalog, search, documents, forms and storage** were built as separate packages with private local files. *Why:* each part can be tested and replaced on its own.
