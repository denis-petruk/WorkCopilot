# Roadmap

What is left before I call v1 done. Ticket numbers match the ones in [known issues](known-issues.md). Finished work is in the [changelog](../CHANGELOG.md).

| Ticket | What is left | Done when |
| --- | --- | --- |
| 45j, 45m | Confirm the whole path live: search, documents, form, my own Submit click, detected confirmation | Defects marked "live check pending" are confirmed or reopened |
| 45h | Hand fields the app cannot fill to the person in the open tab. The known cases are a city search box with no suggestions and a field the page cannot locate | Such a posting reaches the person instead of being set aside |
| 45g | Ask work authorization for countries other than the searched one, once each | No posting is parked twice for the same missing fact |
| 45i | Rank evidence by meaning rather than shared words; keep administrative requirements for the writer; store commute and relocation preferences | Letters answer what each posting asks for |
| 45i2 | Fill the résumé page better, group skills correctly, keep résumé and letter in agreement | The rows under 45i2 in known issues are closed |
| 45d, 45d2 | Read only boards that changed; smaller messages and trace defects | The rows under 45d and 45d2 are closed |
| 45k, 45l | Make `python -m job_automation` with no arguments lead straight into the automatic run; remove code v1 does not use | One entry point, no unused settings |

## Later, if v1 earns it

- **A fully local mode.** The Ollama and Groq adapters are frozen, not deleted. The local model I tried dropped education and credentials when it read a résumé.
- **Sign-in and email codes.** The code exists and is frozen, because public Greenhouse forms need no account.
- **Other job sites**, such as Lever, Ashby and Workday.

## Not planned

- A program that clicks Submit for you, or a model that can.
- Solving or avoiding a CAPTCHA.
- LinkedIn, as a source or a destination.
