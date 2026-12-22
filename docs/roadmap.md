# Roadmap

What is left before I call v1 done. The areas match the ones in [known issues](known-issues.md). Finished work is in the [changelog](../CHANGELOG.md).

| Area | What is left | Done when |
| --- | --- | --- |
| Live check | Repeat the [stand-in run](proof.md) on a real employer's form, with the current writing rules, a live CAPTCHA and the macOS and Windows launchers | Defects marked "live check pending" are confirmed or reopened |
| Forms | Hand fields the app cannot fill to the person in the open tab. The known cases are a city search box with no suggestions and a field the page cannot locate | Such a posting reaches the person instead of being set aside |
| Questions | Ask work authorization for countries other than the searched one, once each | No posting is parked twice for the same missing fact |
| Writing | Find the required skills that are still missed on unfamiliar postings; rank evidence by meaning rather than shared words; keep administrative requirements for the writer; store commute and relocation preferences | Letters answer what each posting asks for |
| Polish | Fill the résumé page better, group skills correctly, keep résumé and letter in agreement | The Polish rows in known issues are closed |
| Loop, Reliability | Read only boards that changed; smaller messages and trace defects | The Loop and Reliability rows are closed |
| Cleanup | Make `python -m job_automation` with no arguments lead straight into the automatic run; remove code v1 does not use | One entry point, no unused settings |
| Matching | Add skill names from professions outside software to the catalog | A marketing profile is matched by meaning, not only by exact wording |

## Later, if v1 earns it

- **A fully local mode.** The Ollama and Groq adapters are frozen, not deleted. The local model I tried dropped education and credentials when it read a résumé.
- **Sign-in and email codes.** The code exists and is frozen, because public Greenhouse forms need no account.
- **Other job sites**, such as Lever, Ashby and Workday.

## Not planned

- A program that clicks Submit for you, or a model that can.
- Solving or avoiding a CAPTCHA.
- LinkedIn, as a source or a destination.
