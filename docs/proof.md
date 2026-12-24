# Proof of a full run

One recorded run on 2026-12-23, start to finish in **90 seconds**: the real app driven in real Chrome, with the live NVIDIA model. The person, the résumé, the companies and the jobs are invented. The job site was a local copy, and a proxy blocked everything else, so no employer received anything. A script played the person: it approved the documents and clicked Submit.

[**Watch the video**](images/flow.webm) (real speed). It shows the version of that day. Since then the page no longer asks the two questions, forms are filled in a Chrome without a window, and two switches can skip the stops. The pictures are of today's page, from a scripted run with invented data: [key](images/1-key.png) · [check](images/2-check.png) · [approve](images/3-approve.png) · [submit](images/4-submit.png) · [on a phone](images/4-submit-phone.png) · [done](images/5-done.png).

| What should happen | What happened |
| --- | --- |
| Nothing is sent before the person sees it | 39 work lines were shown first; 10 personal lines stayed on the computer |
| At most three questions, none during the run | Two: allowed to work in Canada, sponsorship needed. The page no longer asks them |
| Jobs that cannot fit are left out | The senior role and the US-only role never reached the model |
| Two stops per job | Four jobs, eight stops: approve, Submit, four times over |
| Legal answers only for the country the person answered for | Three Canadian forms filled. A Vancouver job with a form about the US was left empty for the person |
| Pay and "I certify this is true" are the person's | Left empty and listed on all four forms |
| Only the person sends it | Four clicks by the person, all four noticed |
| No name, contact detail, street, postal code or link reaches the model | 0 found in all 14 requests |

14 model requests, all answered; 14,941 tokens in, 3,675 out.

## The same run with a real résumé

I also ran it for five minutes with my own five-page résumé, with my name and contacts replaced. The jobs came from the live Greenhouse boards and the forms had the employers' real questions, but were filled in on local copies.

- **Seven applications in five minutes**, two stops each, nothing asked in between. The first was ready to read after about 75 seconds.
- **70 model requests, 0 identifiers**, neither my real ones nor the replaced ones.
- Every résumé and letter was one page. I found nothing false in them.

That video stays private, because it shows my work history.

## What these runs found

Each of these was a real failure in an earlier try on the same day. Each has a test now.

- A long résumé did not load: one emptied link spoiled the whole answer, and the model left out two of three projects.
- About 200 skills never fitted on one page, so all four matching jobs were skipped.
- The page flashed the question for a name while it was still reading the name.
- "Do you need sponsorship?" was answered for Canada on a form that asks about the US.
- "How did you hear about us?" got "Company website" for a job found on a job board. This was fixed after the recording.

## Not proven

This is about the recorded run. Later I sent real applications with the app: see the [changelog](../CHANGELOG.md).

- **No real employer's form was touched.** Real pages have date pickers, city boxes and CAPTCHAs that a local copy lacks.
- The macOS and Windows launchers were not run.
- One real résumé and one invented one are two people, not a study.
- The letters are true, but they read like a list of résumé lines.

## Repeat it

Offline, no model or site calls:

```bash
.venv/bin/python -m pytest -q tests/integration/test_search.py tests/integration/test_never_twice.py \
  tests/entrypoints/test_web_flow_browser.py
```

Live: `./start-workcopilot.sh` with your own key. The local copy of the job site is not in the repository.
