# Roadmap

What is left before I call v1 done. The areas match the ones in [known issues](known-issues.md). Finished work is in the [changelog](../CHANGELOG.md).

| Area | What is left | Done when |
| --- | --- | --- |
| Live check | Repeat the [stand-in run](proof.md) with the new page and run, then on a real employer's form, with the current writing rules, a live CAPTCHA and the macOS and Windows launchers | Defects marked "live check pending" are confirmed or reopened |
| Questions | Offer the two questions for more countries than the one on the résumé | Jobs in a second country are not all skipped |
| Writing | Find the required skills that are still missed on unfamiliar postings; rank evidence by meaning rather than shared words; keep administrative requirements for the writer; store commute and relocation preferences | Letters answer what each posting asks for |
| Polish | Fill the résumé page better, group skills correctly, keep résumé and letter in agreement | The Polish rows in known issues are closed |
| Loop, Reliability | Read only boards that changed; smaller messages and trace defects | The Loop and Reliability rows are closed |
| Matching | Add skill names from professions outside software to the catalog | A marketing profile is matched by meaning, not only by exact wording |

## Later, if v1 earns it

- **A fully local mode.** I removed the Ollama adapter. The local model I tried dropped education and credentials when it read a résumé.
- **Sign-in and email codes.** I removed them: public Greenhouse forms need no account.
- **Other job sites**, such as Lever, Ashby and Workday.

## Not planned

- A program that clicks Submit for you, or a model that can.
- Solving or avoiding a CAPTCHA.
- LinkedIn, as a source or a destination.
