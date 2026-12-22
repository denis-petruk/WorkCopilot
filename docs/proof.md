# Proof of a full run

Run on 2026-12-22, live NVIDIA Build model, one invented person (Toronto, two-page PDF résumé). Web run at commit `95f53aa`. Greenhouse was a local stand-in with four invented postings; a network proxy blocked every other site.

[Video](images/flow.webm) · [profile](images/web-profile.png) · [review](images/web-review.png) · [question](images/web-question.png) · [filled form](images/web-form.png) · [handoff](images/web-handoff.png) · [finished](images/web-finished.png)

| Check | Result |
| --- | --- |
| Web page: key, upload, confirm, Start, review, questions, Submit, "Nothing left" | Pass, after fixes |
| Person clicks Submit in Chrome; app records it | Pass (2.4 s, 2.5 s) |
| Stop, then Start again | Pass |
| Second run after restart | Pass: nothing sent, no model calls |
| Senior and US-only postings left out | Pass |
| Salary, attestation, office question answered by the person only | Pass |
| Identifiers in 120 model request bodies (name, email, phone, address, links) | 0 found |
| Terminal `auto`: asks, stops on Ctrl-C | Pass, after fixes |
| Written documents, invented postings (judged at `95f53aa`) | **Partly fails:** one posting got the master résumé and no letter; a summary read like a letter; a rewrite returned the same letter |
| Written documents, three real postings (`--no-form`, read only; judged at `95f53aa`) | **Fails:** one letter repeated its whole text; two claimed unsupported experience; project lines duplicated and cut off; skills dropped; two weak fits scored full coverage |

Final web run: 3 minutes 17 seconds, 24 model requests (two HTTP 502, retried), 37,110 prompt and 6,254 completion tokens. Real postings: 294 boards read, 47 requests.

Found and fixed: Start did not work from the page; radio and checkbox answers were never applied, so such forms never reached Submit; addresses on "Crescent" or "Place" streets were not redacted; terminal `auto` failed on an unconfirmed profile and hung after Ctrl-C.

The documents were judged at `95f53aa`, before later writing fixes. Those fixes have not been judged live.

Not tested: a real employer's form, a live CAPTCHA, a system keychain, the macOS and Windows launchers.

## Repeat it

Offline, no model or site calls:

```bash
uv sync --locked --extra test --extra browser
.venv/bin/python -m pytest -q tests/integration/test_web_auto_run.py \
  tests/entrypoints/test_web_flow_browser.py tests/unit/forms/test_radio_groups.py \
  tests/entrypoints/test_terminal_ctrl_c.py
```

Live: `python -m job_automation web` with your own key. The stand-in site and proxy used here are not in the repository.
