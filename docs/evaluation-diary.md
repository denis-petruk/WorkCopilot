# Evaluation diary: the first real runs

The [evaluation](evaluation.md) uses invented postings and invented people, and it passed. On 2026-12-23 I ran the app on my own résumé and real job forms for the first time. This page says what broke, how I found it, what I changed and why. I left employers and personal details out.

## What happened

| What I saw | Real cause | How I found it | What changed |
| --- | --- | --- | --- |
| A form had a school and a degree that are not mine | Two faults in a row. The heading "Education & certifications" was unknown, so my education was lost. Then a model picked from the first 100 schools of an alphabetical list | Compared the stored profile with the résumé, then read which options the model was shown | Code reads joined headings. Code fills school and degree from the profile, or picks "Other". A model is never asked about education |
| GitHub and LinkedIn were printed twice | A PDF holds a link twice: as text and as a hidden link behind it | Read the decoded text of the file | Each address is kept once, in the documents and on the page that shows what is sent |
| Loading the résumé took two minutes longer than it should | The first answer missed lines of a job. Asking again produced a runaway answer that hit its limit and failed | The trace: 8,192 tokens and `invalid_json`, every time | Code copies the missing lines from the résumé. A second request is capped at 2,048 tokens and 30 seconds |
| The current job had one line instead of six | Same as above: the failed second request left the gap | Compared the stored job with the résumé, line by line | Same fix. Both of my real résumés now keep all their lines |
| The search stopped after three rounds | Every round read all 294 job boards again. In the third, 108 boards answered "too many requests" | The run diary showed the count, the board table showed HTTP 429 | A board is read once per search. Only boards that failed are asked again |
| A machine learning role passed "2+ years as an ML engineer" | The check counted all software work | Read the saved match file against the posting | For machine learning, security, mobile and operations roles, only jobs with such a title count |
| The letter for that role left out my one machine learning job | The writer began with the newest job | Read the letter next to the profile | The prompt puts a job whose title names the kind of work first |
| "I didn't send this one" was ignored | The answer waited for a slow check of the browser page | Followed the order of events in the trace | The answer is taken at once |
| One test failed about once in thirty runs | Not the test. SQLite was deleting a side file while another thread checked it, so a posting failed and was read again | Repeated the test 150 times and printed the hidden error | A file that is just being deleted is skipped. Failed opens went from 84 of 35,171 to 0 of 34,810 |

The letter change and the years rule have not been seen on a real posting yet. The rest is covered by tests, and the résumé fixes were replayed on the real files.

## How I look for a fault

1. **Write down what was seen, without a guess.** "The degree is wrong", not "the model invented it".
2. **Find the first wrong step.** The app saves the profile, the match and the documents, and the trace holds times, token counts and error codes. I read them in order until one is wrong. The degree was wrong on the form, but the fault was in reading the résumé.
3. **Ask whether code or a model made the choice.** If the résumé already says the answer, code should give it. A better prompt is the last thing I try.
4. **Repeat it offline.** I replay the same file or posting without sending anything.
5. **Fix the cause, then add a test with invented data.**
6. **Do not raise a limit to make a test pass.** The unstable test allowed 12 requests and sometimes saw 13. Raising the limit would have hidden a real bug.

## Who answers what, and why

The rule is: **code when the answer is known, a small model for a simple choice, a larger model for writing or judgement, me for anything with legal weight.**

| Step | Who | Why |
| --- | --- | --- |
| Remove contacts, check rules, fill known fields | Code | The same input always gives the same answer, it is free, and I can test it |
| Read the résumé and the postings | Small model (30B) | Much text, simple task. In the comparison it read required years better than the larger one |
| Decide what to search for | Larger model (120B) | It takes judgement, and it is one short request per plan |
| Write the résumé and letter | Larger model (120B) | It invented less and ranked first on all five test postings |
| Pick an option on a form | Small model (30B) | The answer is one of the listed options. Code refuses anything else |
| Write an answer on a form | Larger model (120B) | It has to use real experience and stay true |
| Work permit, sponsorship, pay, signatures, health, origin | Me | A wrong answer is a false statement in my name |

All open fields of a page go in one request, and the answer comes back as a list of field and value. If one of them needs writing, the larger model takes the whole request. Splitting it would save little and add a second thing that can fail.

**Optional consents are the exception I chose.** For questions such as "may we contact you on WhatsApp?" the model judges whether a refusal could hurt the application. Its answer is shown to me before Submit. Before this, no model could touch such a field.

## How personal data stays private

The model needs to know what I did. It does not need to know who I am.

1. **Leave it out.** Code sorts the résumé into work lines and personal lines. Only work lines go into a request.
2. **Show it.** The page lists the exact lines before the first request, and I can hold back more.
3. **Send each step only what it needs.** The search plan gets titles, months, skills and field of study: no employer, school or name.
4. **Check on the way out.** A guard replaces any known name, email or phone number in every request. It is there for the day the first step misses something.
5. **Put it back locally.** Code prints the name and contacts on the PDF and types them into the form.
6. **Keep records without content.** Traces hold counts, times and codes. That was enough to find most of the faults above; for the rest I read files on my own computer.

This is less data, not anonymity. Employers, dates and projects do go to the model, and they can be enough to recognise a person.

## What the evaluation should learn from this

It passed while all of this was broken, because its résumés and forms were too tidy. Still to add:

- a résumé with joined headings, links behind text and jobs without bullet marks
- a form with a school list longer than one page
- a check that every line of a job reaches the profile
- a posting that asks for years in one kind of role
- a search of several rounds with boards that answer "too many requests"

The app's tests cover these cases now. The evaluation does not.
