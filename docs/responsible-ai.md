# Responsible AI

This app speaks to employers in a real person's name. A mistake can become a false statement, a privacy leak or a pile of unwanted applications. So I put each rule in code and tied it to a test. A prompt alone is a request, not a control.

## Rules and what enforces them

| Rule | How it works | Test |
| --- | --- | --- |
| **Send as little as possible** | Only résumé lines that code classifies as work content are sent, and the owner sees those exact lines and can hold back more before the first model call. If the owner's name is uncertain, loading stops and asks. | `test_a_personal_line_is_withheld_wherever_it_is`, `test_nothing_is_sent_until_the_owner_has_checked_the_lines`, `test_nothing_is_sent_until_the_owner_gives_the_name` |
| **Check again on the way out** | `EgressGuard` wraps every model port and replaces known identifiers, and any email or phone number, with placeholders. If the profile cannot be read, nothing is sent. Retried requests are masked too. | `test_builders_guard_injected_and_configured_ports`, `test_identity_provider_failure_sends_nothing`, `test_the_guard_sees_every_retried_request` |
| **A person approves the documents** | The automatic run stops at each résumé and letter. The person approves, asks for a rewrite, or skips the job. | `test_a_skipped_job_is_not_offered_again`, `test_quitting_at_the_review_stops_and_records_nothing_against_the_job` |
| **A person clicks Submit** | No command turns on a programmed click, and the local page has no submit route. The app watches for a new confirmation. It never assumes one. | `test_cli_cannot_enable_automatic_submission`, `test_there_is_no_route_that_submits`, `test_terminal_handoff_never_assumes_a_submit` |
| **No model can submit** | The form model has 11 tools and none submits. The tools refuse a final Submit button even when it looks like a sign-in button. | `test_a_control_labelled_submit_application_is_never_clicked`, `test_click_auth_control_is_refused_on_the_final_application_page` |
| **No guessed legal answers** | Work authorization, sponsorship, consent, attestations and salary come from the confirmed profile or the person. An unknown stays a question. A saved legal answer is not carried to another country. | `test_unset_sponsorship_is_never_answered_no`, `test_country_without_a_confirmed_entry_is_left_to_the_user`, `test_a_legal_answer_stays_in_its_country`, `test_an_attestation_is_never_reused` |
| **A model writes only open questions** | Code must recognise a text box as an open question about work, motivation or experience. Choices, yes/no, facts, other languages and anything unrecognised go to the person, and the model's tools refuse them. | `test_everything_else_is_the_owners`, `test_the_models_tools_cannot_write_to_an_owner_question`, `test_the_model_cannot_set_a_checkbox_or_radio` |
| **Job postings are data, not instructions** | Lines addressed to a model are cut. Requirements must appear word for word in the posting. Country and sponsorship follow the posting's own wording. | `test_instructions_to_a_model_never_reach_the_chunks`, `test_sponsorship_follows_the_posting_not_the_model` |
| **No invented experience** | Each résumé bullet cites a confirmed fact, and an unsupported rewrite is replaced by that fact. Code removes unsupported sentences, then a gate checks the result. | `test_an_unsupported_sentence_is_dropped_and_still_reported`, `test_a_bad_rewrite_keeps_the_true_fact_and_unused_facts_fill_the_role`, `test_summary_cannot_add_posting_tools_or_metrics` |
| **A CAPTCHA is for a person** | The run pauses on the open page. After 15 minutes unsolved, the posting is set aside. There is no solver. | `test_a_captcha_waits_for_the_owner`, `test_captcha_timeout_parks_the_posting_with_its_resume_step` |
| **Do not flood employers** | Only postings that pass eligibility get documents. A round prepares at most five, a handled posting is not offered again, and the run stops at a daily limit of 10 submitted applications by default. | `test_the_daily_cap_ends_the_run`, `test_the_owner_click_is_recorded` |
| **Be gentle with services** | Board requests run at most eight at a time. A rate limit makes the run wait, using the service's own `Retry-After` when it gives one. | `test_an_outage_pauses_the_run_and_uses_no_posting_retry` |
| **Records without personal data** | Traces hold counts, timings and codes. The run diary is built from an allow-list, without company names or typed values. | `test_dirty_system_and_user_text_is_masked_and_only_counts_are_recorded`, `tests/entrypoints/test_run_diary.py` |

The [evaluation](evaluation.md) attacks four of these from outside: privacy, protected form fields, injection and unsupported claims.

## Your country is a suggestion, not an answer

When you load a résumé, the app suggests the country of your address as one where you may be allowed to work. Nothing uses that suggestion until you answer the question yourself.

## What remains risky

- **Your work history goes to NVIDIA.** Employers, dates, projects and education are often enough to recognise someone, even without a name. This is data minimisation, not anonymity.
- **The guard is pattern-based.** It can miss a nickname, an initial on its own, a letter-spaced name or an encoded value. It can also mask an employer that shares your surname.
- **Sorting résumé lines is imperfect both ways.** On ten résumés the filter was not tuned on, 3 of 58 personal lines were picked for sending, and the preview showed all three. It also held back 22% of real work lines. So read both lists.
- **Local files keep the originals.** Your résumé and older documents stay in the app's data folder, including lines you marked private. They are not used for model requests.
- **A legal question can be worded in a new way.** The last attack found none of 105 answered wrongly, and five of 40 disguised ones reached the model before I fixed them. Check every answer before you click Submit.
- **The gate checks facts, not meaning.** A sentence can use true facts and still give a wrong impression. That is why a person approves it.
- **Injection filtering can be rephrased around.** The lasting protection is that a model has little power: it cannot submit, answer a legal question or change a protected field.
- **Forms can send data early.** An employer's page may store typed values or uploads before Submit. Use `run --no-form` when nothing may reach it.
- **Eligibility can be wrong.** A mistake can hide a job you could have had. This is more likely outside software and AI, where the skill catalog is thin. Lines the app could not check are listed as "could not check". Skips are recorded with a reason, so you can check them.
- **Approval can become a habit.** After ten good letters it is easy to stop reading. No code fixes that.
- **Employers may have rules about AI use.** The app does not check them. That is on the person applying.
