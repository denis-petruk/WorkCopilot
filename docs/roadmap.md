# Roadmap

What is left before I call v1 done. The areas match the ones in [known issues](known-issues.md). Finished work is in the [changelog](../CHANGELOG.md).

| Area | What is left | Done when |
| --- | --- | --- |
| Live check | Check the rows marked "live check pending" against the real runs, and try a live CAPTCHA, auto submit from the Chrome without a window and the Windows launcher | Defects marked "live check pending" are confirmed or reopened |
| Countries | Let the owner name a second country they may work in | Jobs there are not all skipped |
| Evaluation | Grade the model's answers on forms, not only that protected fields are safe | A wrong "3 years" or an invented tool fails a check |
| Writing | Make letters read less like a list of résumé lines; find the required skills that are still missed on unfamiliar postings; rank evidence by meaning rather than shared words; keep administrative requirements for the writer; store commute and relocation preferences | Letters answer what each posting asks for |
| Polish | Fill the résumé page better, group skills correctly, keep résumé and letter in agreement | The Polish rows in known issues are closed |
| Loop, Reliability | Read only boards that changed; smaller messages and trace defects | The Loop and Reliability rows are closed |
| Matching | Add skill names from professions outside software to the catalog | A marketing profile is matched by meaning, not only by exact wording |

## Later, if v1 earns it

- **A fully local mode.** I removed the Ollama adapter. The local model I tried dropped education and credentials when it read a résumé.
- **Sign-in and email codes.** I removed them: public Greenhouse forms need no account.
- **Other job sites**, such as Lever, Ashby and Workday.

## Not planned

- A model that can click Submit. Auto submit is code, behind a switch.
- Solving or avoiding a CAPTCHA.
- LinkedIn, as a source or a destination.
