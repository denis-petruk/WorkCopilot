# Proof of a full run

Run on 2026-12-22 at commit `66b9a1f`: the real `web` command driven in Chrome, the live NVIDIA model, one invented person. Greenhouse was a local stand-in with invented postings; a proxy blocked other sites.

The video and screenshots show the page as it looked in that run. I redesigned it and rewrote its wording later the same day, and checked the new page with a scripted run in real Chrome, not with the live model. On 2026-12-23 I rebuilt the page and the run around two questions and two stops per job, so the rows about released lines, asked questions and reposts describe the older version. *Live check pending* for the new one.

[Video](images/flow.webm) (sped up) · [screenshots](images). The 2x screenshots come from a second pass over the same data (5 more requests, 0 identifiers, nothing submitted); form and finished views are 1x from the recorded run.

| Step | Result |
| --- | --- |
| Lines shown before sending; one kept line released | Pass: nothing sent first |
| Review and approve documents | Pass, no warnings |
| Salary, legal, office, certification questions | Answered by the person only |
| Stop at handoff, Start | Pass |
| Person clicks Submit; app notices | Pass, twice (2.4 s, 2.5 s) |
| Not submitted, then offered again | Pass |
| Reposted job | Pass: asks first |
| Senior and US-only postings | Left out |
| One more Start | Nothing left, 0 model requests |
| Name, contact details, address, links in 28 requests | 0 found (city is sent in job lines) |
| Word from a withheld line in any request | Not found |
| Released line in requests | 1, as intended |
| No browser offer to save the key | **Fail** (W-5) |

Run time 8 min 37 s with the person's steps; 28 model requests, all HTTP 200; 51,282 prompt and 8,184 completion tokens; 184 s of model time.

## Failures and limits

- A first recording hit a test-driver bug and was restarted (6 requests, 0 identifiers).
- The driver's time limit cut one script; the app waited and another carried on.
- Fixed after rehearsals: a certification answered by the person never reached the form; the email was cut off. The key-prompt fix did not work.
- Open ([known issues](known-issues.md)): notice period typed as `0`; "CA" for Canada; documents re-approved after Stop; a progress line cut.
- The city box offered no suggestions; the person typed it.
- Not tested: a real employer's form, a CAPTCHA, a system keychain, the macOS and Windows launchers. The Linux launcher started from a fresh download and served the page. Not rerun here: terminal `auto`, real postings, an older profile.

## Repeat it

Offline, no model or site calls:

```bash
uv sync --locked --extra test --extra browser
.venv/bin/python -m pytest -q tests/integration/test_search.py tests/integration/test_never_twice.py \
  tests/entrypoints/test_web_flow_browser.py
```

Live: `python -m job_automation web` with your own key. The stand-in site is not in the repository.
